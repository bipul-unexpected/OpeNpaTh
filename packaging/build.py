#!/usr/bin/env python3
"""Build an OpenPath application from this source tree.

Run this on the kind of computer you want the app for. A Windows PC builds
the Windows exe. A Mac builds the Mac app. Linux builds the Linux binary.
One system cannot build the other two.

From the OpeNpaTh folder:

    py -3 packaging/build.py
    python3 packaging/build.py

Output:

    packaging/dist/OpeNpaTh.exe         Windows dashboard
    packaging/dist/op.exe               Windows command line
    packaging/dist/OpeNpaTh.app         macOS dashboard
    packaging/dist/op                   macOS and Linux command line
    packaging/dist/OpeNpaTh             Linux dashboard

Edit server.py, index.html, or openpath_cli.py, run this again, and the new programs are yours.
The script installs PyInstaller into the current Python if it is missing.
"""
from __future__ import annotations

import os
import platform
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACK = Path(__file__).resolve().parent
DIST = PACK / "dist"
WORK = PACK / "build"
SERVER = ROOT / "server.py"
CLI = ROOT / "openpath_cli.py"
INDEX = ROOT / "index.html"
SDK = ROOT / "openpath_client.py"
MARK = ROOT / "design" / "OpeNpaTh.png"
REQ = ROOT / "requirements.txt"


def _need(path: Path) -> None:
    if not path.is_file():
        sys.stderr.write(f"Missing {path}. Run this from a full OpenPath clone.\n")
        sys.exit(1)


def _ensure_runtime() -> None:
    """The exe only contains libraries this Python can import.

    server.py loads FastAPI inside a try, so PyInstaller treats a failed import
    as optional and leaves it out. The finished program then opens, prints
    "Missing Python packages", and the window closes.
    """
    needed = ("fastapi", "uvicorn", "psutil", "pydantic")
    missing = [name for name in needed if not _imports(name)]
    if not missing:
        return
    print(f"This Python ({sys.executable}) does not have: {', '.join(missing)}")
    print("Installing requirements.txt into that Python, then building.")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(REQ)])
    still = [name for name in needed if not _imports(name)]
    if still:
        sys.stderr.write(
            "Still missing after pip install: " + ", ".join(still) + "\n"
            "Run this with the Python that can import fastapi, for example:\n"
            "  py -3 packaging/build.py\n"
        )
        sys.exit(1)


def _imports(name: str) -> bool:
    try:
        __import__(name)
        return True
    except ImportError:
        return False


def _ensure_pyinstaller() -> None:
    if _imports("PyInstaller"):
        return
    cmd = [sys.executable, "-m", "pip", "install", "pyinstaller>=6.0"]
    print("Installing PyInstaller:", " ".join(cmd))
    subprocess.check_call(cmd)


def _windows_icon() -> str | None:
    """Vista-style .ico that wraps the PNG. PyInstaller will not take a PNG on Windows."""
    if platform.system() != "Windows" or not MARK.is_file():
        return None
    png = MARK.read_bytes()
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    dest = PACK / "OpeNpaTh.ico"
    dest.write_bytes(header + entry + png)
    return str(dest)


def _data(src: Path, dest: str) -> str:
    # PyInstaller wants src<sep>dest. The separator is ; on Windows and : elsewhere.
    return f"{src}{os.pathsep}{dest}"


def _common(name: str, work: Path, icon: str | None) -> list:
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", name,
        "--distpath", str(DIST),
        "--workpath", str(work),
        "--specpath", str(work),
        "--paths", str(ROOT),
        "--add-data", _data(INDEX, "."),
        "--add-data", _data(SDK, "."),
        "--add-data", _data(MARK, "design"),
        "--collect-all", "uvicorn",
        "--collect-all", "fastapi",
        "--collect-all", "starlette",
        "--collect-all", "pydantic",
        "--collect-all", "psutil",
        "--hidden-import", "pydantic_core",
    ]
    if icon:
        cmd += ["--icon", icon]
    return cmd


def _command(system: str, icon: str | None) -> list:
    cmd = _common("OpeNpaTh", WORK, icon)
    if system == "Darwin":
        cmd += ["--onedir", "--windowed", "--osx-bundle-identifier", "id.biz.openpath"]
    else:
        # Console stays open after a double-click so the address is visible and Ctrl+C stops it.
        cmd += ["--onefile", "--console"]
    cmd.append(str(SERVER))
    return cmd


def _command_cli(icon: str | None) -> list:
    # A terminal program on every OS, including macOS. It starts the server with --serve.
    cmd = _common("op", PACK / "build-cli", icon)
    cmd += ["--onefile", "--console", str(CLI)]
    return cmd


def main() -> None:
    for path in (SERVER, CLI, INDEX, SDK, MARK, REQ):
        _need(path)
    if sys.version_info < (3, 9):
        sys.stderr.write("OpenPath needs Python 3.9 or newer.\n")
        sys.exit(1)
    system = platform.system()
    if system not in ("Windows", "Darwin", "Linux"):
        sys.stderr.write(f"No application target for {system}. Use start_openpath.sh with Python instead.\n")
        sys.exit(1)
    _ensure_runtime()
    _ensure_pyinstaller()
    icon = _windows_icon()
    print(f"Building with {sys.executable}")
    cmd = _command(system, icon)
    print("Building dashboard:", " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(ROOT))
    cli_cmd = _command_cli(icon)
    print("Building command line:", " ".join(cli_cmd))
    subprocess.check_call(cli_cmd, cwd=str(ROOT))
    if system == "Linux":
        binary = DIST / "OpeNpaTh"
        binary.chmod(0o755)
        (DIST / "op").chmod(0o755)
        desktop = DIST / "OpeNpaTh.desktop"
        desktop.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=OpeNpaTh\n"
            "Comment=Local folder gateway for AI agents\n"
            f"Exec={binary}\n"
            "Terminal=true\n"
            "Categories=Development;\n",
            encoding="utf-8",
        )
        desktop.chmod(0o755)
        print(f"Desktop entry: {desktop}")
        print("Double-click OpeNpaTh.desktop, or run the OpeNpaTh file next to it.")
    out = {
        "Windows": DIST / "OpeNpaTh.exe",
        "Darwin": DIST / "OpeNpaTh.app",
        "Linux": DIST / "OpeNpaTh",
    }[system]
    cli_out = DIST / ("op.exe" if system == "Windows" else "op")
    print(f"\nBuilt {out}")
    print(f"Built {cli_out}")
    if not out.exists() or not cli_out.exists():
        sys.stderr.write("PyInstaller finished but an expected file is not there.\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
