"""Command line against a throw-away server. Does not open a folder window or a tunnel."""
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import openpath_cli  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok " if cond else "  FAIL ") + name + ("" if cond else f"   -> {info}"))


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = openpath_cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def shortcut_fields(lnk):
    script = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s)\n"
        "Write-Output $s.TargetPath\nWrite-Output $s.Arguments\n"
    ) % ("'" + str(lnk).replace("'", "''") + "'")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True, text=True, timeout=30, check=False,
    )
    lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    target = lines[0] if lines else ""
    arguments = lines[1] if len(lines) > 1 else ""
    return target, arguments


def check_windows_install():
    """Install into a throw-away folder. Does not touch the real desktop or the registry."""
    install_root = tempfile.mkdtemp(prefix="op-install-")
    src = tempfile.mkdtemp(prefix="op-install-src-")
    os.environ["OPENPATH_INSTALL_DIR"] = install_root
    try:
        import server as op_server
        exe = Path(src) / "OpeNpaTh.exe"
        command = Path(src) / "op.exe"
        exe.write_bytes(b"MZ-test")
        command.write_bytes(b"MZ-op")
        installed = op_server.install_windows_app(exe)
        root = Path(install_root)
        check("install copies the program", installed.is_file() and installed.read_bytes() == b"MZ-test", str(installed))
        check("install copies the command", (installed.parent / "op.exe").read_bytes() == b"MZ-op")
        desktop = root / "Desktop" / "OpeNpaTh.lnk"
        start = root / "Start Menu" / "OpeNpaTh.lnk"
        remove = root / "Start Menu" / "Uninstall OpeNpaTh.lnk"
        shell = root / "Start Menu" / "OpeNpaTh Command.lnk"
        check("desktop shortcut", desktop.is_file(), str(desktop))
        check("start menu shortcut", start.is_file())
        target, arguments = shortcut_fields(start)
        check("start menu shortcut opens the installed program",
              os.path.normcase(target) == os.path.normcase(str(installed)) and arguments == "",
              repr((target, arguments)))
        target, arguments = shortcut_fields(remove)
        check("uninstall shortcut passes --uninstall", arguments == "--uninstall", repr(arguments))
        target, arguments = shortcut_fields(shell)
        check("command shortcut opens the installed op.exe",
              "op.exe" in target.lower() or "op.exe" in arguments.lower(), repr((target, arguments)))
        _root, _desktop, _start, registry = op_server._windows_install_layout()
        check("a test install does not write the real uninstall entry", registry is False)
        op_server.uninstall_windows_app(yes=True)
        check("uninstall removes the desktop shortcut", not desktop.exists())
        check("uninstall removes the start menu shortcut", not start.exists())
    finally:
        os.environ.pop("OPENPATH_INSTALL_DIR", None)
        shutil.rmtree(src, ignore_errors=True)
        shutil.rmtree(install_root, ignore_errors=True)


def main():
    data = tempfile.mkdtemp(prefix="op-cli-data-")
    ws = tempfile.mkdtemp(prefix="op-cli-ws-")
    one = tempfile.mkdtemp(prefix="op-cli-a-")
    two = tempfile.mkdtemp(prefix="op-cli-b-")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    try:
        code, out, _err = run([])
        check("no arguments prints the guide", code == 0 and "op up" in out and "openpath up" not in out, out)
        code, out, _err = run(["--version"])
        server = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
        match = re.search(r'^VERSION\s*=\s*"([^"]+)"', server, re.M)
        check("version matches server.py", code == 0 and match and out.strip() == match.group(1) == openpath_cli.VERSION, out.strip())

        code, out, err = run([
            "--data", data, "up", "--port", str(port), "--workspace", ws, "--tunnel", "none",
        ])
        check("up starts the server", code == 0 and base in out, err or out)
        up_out = out
        code, out, err = run(["--base", base, "status"])
        check("this source is the server that answered", "1.3.0" in out, up_out + "\n" + out + err)

        code, out, err = run(["--data", data, "status"])
        check("status hides tokens", code == 0 and "op_live_" not in out and "Access" in out, err or out)
        check("status names the mode", "FULL_AUTO" in out, out)

        code, out, err = run([
            "--base", base, "start", "--folder", ws, "--goal", "cli note",
            "--agents", "2", "--separate", "--agent-folder", one, "--agent-folder", two, "--no-tunnel",
        ])
        check("start makes a project", code == 0 and "Project" in out, err or out)
        code, out, err = run(["--base", base, "validate", ws])
        check("validate accepts the project folder", code == 0 and out.startswith("ok"), err or out)

        code, out, err = run(["--base", base, "projects"])
        check("projects lists the active one", code == 0 and "*" in out, err or out)

        code, out, err = run(["--base", base, "goal"])
        check("goal prints the text", code == 0 and "cli note" in out, err or out)

        code, _out, err = run(["--base", base, "goal", "set", "--text", "cli note revised"])
        check("goal set", code == 0, err)
        code, out, err = run(["--base", base, "goal"])
        check("goal shows the revision", code == 0 and "revised" in out, err or out)

        code, out, err = run(["--base", base, "agents"])
        check("agents lists both lanes", code == 0 and "Agent 1" in out and "Agent 2" in out, err or out)
        check("agent folders are the ones requested", one in out and two in out, out)

        code, out, err = run(["--base", base, "activity"])
        check("activity reports a count", code == 0 and "steps:" in out, err or out)
        code, out, err = run(["--base", base, "activity", "--agent", "Agent 1"])
        check("one agent activity", code == 0 and "Agent 1" in out, err or out)

        code, _out, err = run(["--base", base, "board", "say", "--text", "from the operator", "--to", "all"])
        check("board say", code == 0, err)
        code, out, err = run(["--base", base, "board"])
        check("board shows the operator", code == 0 and "from the operator" in out, err or out)

        code, out, err = run(["--base", base, "connection", "--agent", "Agent 1"])
        check("connection prints that agent's token", code == 0 and "op_live_" in out and "Agent 1" in out, err or out)

        code, out, err = run(["--base", base, "access"])
        check("access starts as folder", code == 0 and out.strip() == "folder", out)
        code, out, err = run(["--base", base, "access", "full", "--yes"])
        check("access full", code == 0 and "full" in out, err or out)
        code, _out, err = run(["--base", base, "access", "folder", "--yes"])
        check("access back to folder", code == 0, err)

        code, out, err = run(["--base", base, "mode", "strict"])
        check("mode strict", code == 0 and "MANUAL_APPROVAL" in out, err or out)
        code, _out, err = run(["--base", base, "mode", "full"])
        check("mode full", code == 0, err)

        code, _out, err = run(["--base", base, "provider", "set", "--concurrency", "3", "--steps", "5"])
        check("provider settings save without printing a key", code == 0 and "saved" in _out.lower(), err or _out)
        code, out, err = run(["--base", base, "provider"])
        check("provider shows the saved budget", code == 0 and "step_budget: 5" in out and "sk-" not in out, err or out)

        code, out, err = run(["--base", base, "config", "set", "read", "on"])
        check("config set permission", code == 0 and "saved" in out, err or out)
        code, out, err = run(["--base", base, "config", "set", "not-a-real-setting", "1"])
        check("unknown setting is refused", code == 1, out or err)

        code, out, err = run(["--base", base, "exec", "--", "echo", "cli-ok"])
        check("exec runs in the folder", code == 0 and "cli-ok" in out, err or out)

        code, out, err = run(["--base", base, "audit"])
        check("audit lists rows", code == 0 and "events:" in out, err or out)
        code, out, err = run(["--base", base, "git"])
        check("git reports the folder", code == 0, err or out)
        code, out, err = run(["--base", base, "files"])
        check("files prints the tree", code == 0, err or out)
        code, out, err = run(["--base", base, "approvals"])
        check("approvals answers", code == 0, err or out)
        code, out, err = run(["--base", base, "processes"])
        check("processes answers", code == 0, err or out)
        code, out, err = run(["--base", base, "log"])
        check("log answers", code == 0, err or out)
        code, out, err = run(["--base", base, "check"])
        check("self-test answers", code == 0 and "local" in out, err or out)
        code, out, err = run(["--base", base, "tunnel"])
        check("tunnel status stays local", code == 0 and "cloudflare" in out and "http" not in out.lower(), out)

        code, _out, err = run(["--base", base, "crush", "--yes"])
        check("crush", code == 0, err)
        code, _out, err = run(["--base", base, "rearm"])
        check("rearm", code == 0, err)

        code, out, err = run(["--data", data, "down"])
        check("down stops the server", code == 0, err or out)
        code, _out, err = run(["--base", base, "status"])
        check("status after down says it is not running", code == 1 and "not answering" in err, err)
    finally:
        try:
            run(["--data", data, "down"])
        except Exception:
            pass
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(ws, ignore_errors=True)
        shutil.rmtree(one, ignore_errors=True)
        shutil.rmtree(two, ignore_errors=True)

    if os.name == "nt":
        check_windows_install()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
