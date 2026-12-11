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


def _ensure_pyinstaller() -> None:
    try:
        import PyInstaller  # noqa: F401
        return
    except ImportError:
        pass
    cmd = [sys.executable, "-m", "pip", "install", "pyinstaller>=6.0"]
    print("Installing PyInstaller:", " ".join(cmd))
    subprocess.check_call(cmd)


def _data(src: Path, dest: str) -> str:
    # PyInstaller wants src<sep>dest. The separator is ; on Windows and : elsewhere.
    return f"{src}{os.pathsep}{dest}"


def _common(name: str, work: Path) -> list:
    return [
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
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "fastapi",
        "--hidden-import", "pydantic",
        "--hidden-import", "psutil",
    ]


def _command(system: str) -> list:
    cmd = _common("OpeNpaTh", WORK)
    if system == "Darwin":
        cmd += ["--onedir", "--windowed", "--osx-bundle-identifier", "id.biz.openpath"]
    else:
        cmd += ["--onefile", "--console"]
    cmd.append(str(SERVER))
    return cmd


def _command_cli() -> list:
    # A terminal program on every OS, including macOS. It starts the server with --serve.
    cmd = _common("op", PACK / "build-cli")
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
    _ensure_pyinstaller()
    cmd = _command(system)
    print("Building dashboard:", " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(ROOT))
    cli_cmd = _command_cli()
    print("Building command line:", " ".join(cli_cmd))
    subprocess.check_call(cli_cmd, cwd=str(ROOT))
    if system == "Linux":
        desktop = DIST / "OpeNpaTh.desktop"
        desktop.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=OpeNpaTh\n"
            "Comment=Local folder gateway for AI agents\n"
            "Exec=OpeNpaTh\n"
            "Terminal=true\n"
            "Categories=Development;\n",
            encoding="utf-8",
        )
        print(f"Desktop entry: {desktop}")
        print("Move OpeNpaTh onto your PATH, or change Exec= to the full path of the binary.")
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
