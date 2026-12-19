#!/usr/bin/env python3
"""OpenPath command line. Same local server as the dashboard, every operator action.

The command is op.

From a clone, in this folder:

    op
    py -3 openpath_cli.py

Build your own op program (this computer's OS only):

    py -3 packaging/build.py
    python3 packaging/build.py

The built program is packaging/dist/op.exe on Windows, or packaging/dist/op
on macOS and Linux. Edit this file or server.py, then build again.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

# Keep this in step with VERSION in server.py.
VERSION = "1.3.0"
AGENT_DOC_URL = "https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/docs/AI-AGENTS.md"

GUIDE = """
OpenPath command line  v{version}

The dashboard and this program share one local server. Start it, then use
the commands below. Pass --help after any command for its options.

  op up                         start the server on this computer
  op down                       stop the server you started
  op status                     mode, folder, access, agents
  op browse                     open the system folder window
  op start --folder DIR --goal "..." --agents 2 --separate --no-tunnel
  op projects                   list projects
  op use NAME                   make a project the active one
  op goal                       show the goal
  op goal set --text "..."      replace the goal
  op goal draft --hint "..."    ask the saved provider to draft it
  op agents                     list agents
  op agents set --count 2 --separate --agent-folder DIR
  op agents run                 run agents with the saved provider key
  op agents stop                stop those agents (the server stays up)
  op activity                   every agent's steps
  op activity --agent "Agent 1"
  op board                      shared messages
  op board say --text "..." --to all
  op connection                 text to paste into an AI (includes tokens)
  op prompt                     agent guide link + prompt to copy
  op access                     folder or full
  op access full --yes          open the folder fence (still blocks disk wipes)
  op access folder              put the folder fence back
  op admin                      Windows: restart as Administrator
  op mode full|hybrid|strict
  op provider                   show the local model settings (key stays hidden)
  op provider set --preset openai --key sk-... --base-url https://api.openai.com/v1
  op tunnel                     tunnel status
  op tunnel start cloudflare    public address (only when you ask)
  op crush --yes                stop tunnels and lock the folder
  op rearm                      unlock after crush
  op exec -- git status         run a command in the folder
  op approvals                  waiting approvals
  op git                        git status inside the folder
  op audit                      recent audit rows
  op audit recheck ID           would this event be allowed now
  op validate PATH              check a folder before you use it
  op config                     settings
  op check                      local self-test
  op log                        server log lines

Clone the repo, change openpath_cli.py or server.py, then run packaging/build.py.
That writes op for the OS you are on. On Windows the command in this folder is op.bat.
""".format(version=VERSION)

MODES = {
    "full": "FULL_AUTO",
    "hybrid": "SMART_HYBRID",
    "strict": "MANUAL_APPROVAL",
    "FULL_AUTO": "FULL_AUTO",
    "SMART_HYBRID": "SMART_HYBRID",
    "MANUAL_APPROVAL": "MANUAL_APPROVAL",
}
PERM_KEYS = {
    "read": "allow_read", "write": "allow_write", "patch": "allow_patch",
    "delete": "allow_delete", "exec": "allow_exec",
    "allow_read": "allow_read", "allow_write": "allow_write", "allow_patch": "allow_patch",
    "allow_delete": "allow_delete", "allow_exec": "allow_exec",
}


class CliError(Exception):
    pass


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_dir(explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
    elif os.environ.get("OPENPATH_DATA_DIR"):
        path = Path(os.environ["OPENPATH_DATA_DIR"]).expanduser()
    else:
        path = app_root()
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def note_path(explicit: str | None) -> Path:
    return data_dir(explicit) / "openpath.cli.json"


def read_note(explicit: str | None) -> dict | None:
    path = note_path(explicit)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("pid"):
        return None
    return data


def write_note(explicit: str | None, payload: dict) -> None:
    note_path(explicit).write_text(json.dumps(payload), encoding="utf-8")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def process_text(pid: int) -> str:
    try:
        if os.name == "nt":
            script = f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\").CommandLine"
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True, text=True, timeout=20,
            )
            return (out.stdout or "") + (out.stderr or "")
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
        return raw.replace(b"\x00", b" ").decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def looks_like_server(pid: int) -> bool:
    low = process_text(pid).lower()
    return "server.py" in low or "--serve" in low or "openpath" in low


def stop_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            capture_output=True, text=True, timeout=20,
        )
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return


def redact(text: str) -> str:
    text = re.sub(r"op_live_[0-9a-fA-F]+", "op_live_…", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}", "sk-…", text)
    return text


def confirm(args, word: str, sentence: str) -> bool:
    if getattr(args, "yes", False):
        return True
    print(sentence)
    try:
        typed = input(f"Type {word} to continue: ")
    except EOFError:
        return False
    return typed.strip() == word


def parse_value(text: str):
    low = text.lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if text[:1] in "[{":
        return json.loads(text)
    return text


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.key = ""

    def _open(self, method: str, path: str, body: dict | None, timeout: float, authed: bool):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if authed:
            headers["X-OpenPath-UI-Key"] = self._ui_key()
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                kind = resp.headers.get("Content-Type", "")
                return resp.status, kind, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, exc.headers.get("Content-Type", ""), raw
        except urllib.error.URLError as exc:
            raise CliError(
                f"OpenPath is not answering at {self.base}. Start it with: op up"
            ) from exc

    def _ui_key(self) -> str:
        if self.key:
            return self.key
        status, _kind, raw = self._open("GET", "/", None, 10, False)
        if status != 200:
            raise CliError(f"The address {self.base} did not return the dashboard (HTTP {status}).")
        match = re.search(r'UI_KEY\s*=\s*"([^"]+)"', raw.decode("utf-8", "replace"))
        if not match or match.group(1).startswith("__"):
            raise CliError("This page is not a local OpenPath dashboard.")
        self.key = match.group(1)
        return self.key

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None, timeout: float = 30):
        if query:
            path += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        status, kind, raw = self._open(method, path, body, timeout, True)
        text = raw.decode("utf-8", "replace")
        if "json" in kind or text[:1] in "{[":
            try:
                payload = json.loads(text) if text else {}
            except ValueError:
                payload = {"error": text[:500]}
        else:
            payload = {"text": text}
        if status >= 400:
            if isinstance(payload, dict):
                message = payload.get("detail") or payload.get("error") or payload.get("message") or text[:400]
                if isinstance(message, dict):
                    message = message.get("message") or message.get("detail") or json.dumps(message)[:400]
            else:
                message = text[:400]
            raise CliError(f"{message} (HTTP {status})")
        return payload

    def bytes(self, path: str, query: dict | None = None) -> bytes:
        if query:
            path += "?" + urllib.parse.urlencode(query)
        status, _kind, raw = self._open("GET", path, None, 60, True)
        if status >= 400:
            raise CliError(f"Download failed (HTTP {status}).")
        return raw


def resolve_base(args) -> str:
    if getattr(args, "base", None):
        return str(args.base).rstrip("/")
    note = read_note(getattr(args, "data", None))
    if note and pid_alive(int(note["pid"])):
        host = note.get("host") or "127.0.0.1"
        return f"http://{host}:{int(note['port'])}"
    return "http://127.0.0.1:8000"


def projects(client: Client) -> list:
    data = client.call("GET", "/api/projects")
    return list(data.get("projects") or [])


def pick_project(rows: list, name: str | None):
    if name:
        key = name.strip().lower()
        for row in rows:
            if key in (str(row.get("id", "")).lower(), str(row.get("name", "")).lower()):
                return row
        raise CliError(f"No project named {name}. Run: op projects")
    for row in rows:
        if row.get("active"):
            return row
    if len(rows) == 1:
        return rows[0]
    raise CliError("No active project. Run: op start --folder DIR --goal \"...\" --no-tunnel")


def pick_agent(project: dict, name: str | None):
    agents = list(project.get("agents") or [])
    if not name or name == "all":
        return None
    key = name.strip().lower()
    for agent in agents:
        if key in (str(agent.get("id", "")).lower(), str(agent.get("name", "")).lower()):
            return agent
    raise CliError(f"No agent named {name} in {project.get('name')}.")


def print_project_line(row: dict) -> None:
    mark = "*" if row.get("active") else " "
    print(f"{mark} {row.get('name')}  {row.get('id')}")
    print(f"    folder  {row.get('root')}")
    print(f"    agents  {len(row.get('agents') or [])}")


def print_connection(folder: Path, host: str, port: int, public: str = "") -> None:
    shown_host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    base = f"http://{shown_host}:{port}"
    token = ""
    access = "folder"
    try:
        cfg = json.loads((Path(folder) / "openpath_config.json").read_text(encoding="utf-8"))
        token = str(cfg.get("token") or "")
        access = str(cfg.get("access") or "folder")
    except (OSError, ValueError):
        pass
    print("")
    print("  Copy this into an AI agent:")
    print(f"    Read {AGENT_DOC_URL} and use it as your guide.")
    print(f"    Endpoint: {public or base}")
    if public:
        print(f"    Local: {base}")
    elif not public:
        print("    Note: local only - a remote AI agent needs a tunnel URL (op up starts one)")
    if token:
        print(f"    API key: {token}")
        print(f"    Header: Authorization: Bearer {token}")
    else:
        print("    API key: not created yet - open the dashboard once")
    if access == "full":
        print("    Access: full")
    else:
        print("    Access: folder (full: op access full --yes)")
    print("    Call GET /api/handshake first, then do the work I ask.")
    print("")


def _binary_present(name: str, configured: str = "") -> bool:
    if configured:
        path = os.path.expanduser(os.path.expandvars(str(configured).strip().strip('"')))
        return os.path.isfile(path)
    if shutil.which(name):
        return True
    exe = name + (".exe" if os.name == "nt" else "")
    for folder in (Path.home() / ".local" / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
                   Path.home() / "bin", app_root() / "bin"):
        if (folder / exe).is_file():
            return True
    return False


def tunnel_plan(folder: Path, explicit: str | None) -> list[str]:
    """Which tunnel to start: explicit flag, else the configured one, else Cloudflare."""
    if explicit == "none":
        return []
    if explicit == "both":
        return ["cloudflare", "ngrok"]
    if explicit:
        return [explicit]
    try:
        cfg = json.loads((Path(folder) / "openpath_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    tc = cfg.get("tunnel") or {}
    cf = _binary_present("cloudflared", tc.get("cloudflared_path") or "")
    ng = _binary_present("ngrok", tc.get("ngrok_path") or "")
    if cf and tc.get("cf_mode") == "named" and tc.get("cf_tunnel_token"):
        return ["cloudflare"]
    if ng and tc.get("ngrok_authtoken"):
        return ["ngrok"]
    if cf:
        return ["cloudflare"]
    return []


def current_public(client: Client) -> str:
    try:
        state = client.call("GET", "/api/state", timeout=10)
        urls = (state.get("tunnels") or {}).get("urls") or {}
        return str(urls.get("primary") or "")
    except (CliError, OSError, ValueError):
        return ""


def cmd_up(args) -> int:
    note = read_note(args.data)
    if note and pid_alive(int(note["pid"])) and looks_like_server(int(note["pid"])):
        host = str(note.get("host") or "127.0.0.1")
        port = int(note["port"])
        shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
        url = f"http://{shown}:{port}"
        print(f"Already running at {url}")
        print_connection(data_dir(args.data), host, port, current_public(Client(url)))
        if args.open:
            webbrowser.open(url)
        return 0
    folder = data_dir(args.data)
    host = args.host or "127.0.0.1"
    port = int(args.port)
    env = os.environ.copy()
    env["OPENPATH_DATA_DIR"] = str(folder)
    cmd = []
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--serve"]
    else:
        server = Path(__file__).resolve().parent / "server.py"
        if not server.is_file():
            raise CliError(f"server.py is not next to this program ({server}).")
        cmd = [sys.executable, str(server)]
    cmd += ["--host", host, "--port", str(port)]
    if args.workspace:
        cmd += ["--workspace", args.workspace]
    if args.mode:
        cmd += ["--mode", MODES.get(args.mode, args.mode)]
    if args.tunnel == "none":
        cmd += ["--tunnel", "none"]
    if args.rotate_token:
        cmd.append("--rotate-token")
    cmd.append("--open" if args.open else "--no-open")
    log_path = folder / "openpath.server.log"
    flags = {}
    if os.name == "nt":
        flags["creationflags"] = 0x00000200
    else:
        flags["start_new_session"] = True
    with log_path.open("a", encoding="utf-8") as handle:
        proc = subprocess.Popen(cmd, cwd=str(app_root()), env=env, stdout=handle, stderr=subprocess.STDOUT, **flags)
    write_note(args.data, {"pid": proc.pid, "port": port, "host": host})
    shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    base = f"http://{shown}:{port}"
    deadline = time.time() + 25
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            raise CliError(f"The server exited with code {proc.returncode}.\n{tail}")
        try:
            urllib.request.urlopen(base + "/api/ping", timeout=1)
            print(f"OpenPath {VERSION} is up at {base}")
            print(f"Config folder: {folder}")
            client = Client(base)
            providers = tunnel_plan(folder, args.tunnel)
            for provider in providers:
                try:
                    client.call("POST", "/api/tunnel/control", {"action": "start", "provider": provider}, timeout=60)
                    print(f"Tunnel: {provider} starting ...")
                except CliError as exc:
                    print(f"Tunnel {provider}: {exc}")
            if not providers:
                print("Tunnel: none (no cloudflared or ngrok found; re-run install.sh, or use the dashboard)")
            public = current_public(client)
            wait_until = time.time() + (40 if providers and not public else 0)
            while not public and time.time() < wait_until:
                time.sleep(0.5)
                public = current_public(client)
            if providers and not public:
                print("Tunnel: not online yet (op tunnel status)")
            print_connection(folder, host, port, public)
            if args.open:
                print("The dashboard was asked to open in the browser.")
            return 0
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.25)
    raise CliError(f"The server process {proc.pid} did not answer at {base}. See {log_path}")


def cmd_prompt(args) -> int:
    folder = data_dir(args.data)
    note = read_note(args.data) or {}
    host = str(note.get("host") or "127.0.0.1")
    port = int(note.get("port") or 8000)
    public = ""
    pid = int(note.get("pid") or 0)
    if pid and pid_alive(pid):
        shown = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
        public = current_public(Client(f"http://{shown}:{port}"))
    print_connection(folder, host, port, public)
    return 0


def cmd_down(args) -> int:
    note = read_note(args.data)
    if not note:
        print("OpenPath is not running (no server note).")
        return 0
    pid = int(note["pid"])
    if not pid_alive(pid):
        note_path(args.data).unlink(missing_ok=True)
        print("OpenPath was already stopped.")
        return 0
    if not looks_like_server(pid):
        raise CliError(f"PID {pid} is not an OpenPath server. The note was left in place.")
    stop_pid(pid)
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    note_path(args.data).unlink(missing_ok=True)
    print("OpenPath stopped.")
    return 0


def _serve(rest: list[str]) -> int:
    sys.argv = [sys.argv[0], *rest]
    import server
    server.main()
    return 0


def cmd_status(client: Client, _args) -> int:
    state = client.call("GET", "/api/state")
    cfg = state.get("config") or {}
    host = state.get("host") or {}
    ws = state.get("workspace") or {}
    rows = state.get("projects") or []
    active = next((row for row in rows if row.get("active")), None)
    print(f"OpenPath {state.get('version') or 'unknown'}")
    print(f"Address   {client.base}")
    print(f"Mode      {state.get('mode')}")
    print(f"Access    {cfg.get('access', 'folder')}")
    print(f"Account   {'administrator' if host.get('admin') else 'standard'}")
    print(f"Folder    {ws.get('path')}")
    print(f"Crushed   {'yes' if state.get('crushed') else 'no'}")
    urls = ((state.get("tunnels") or {}).get("urls") or {})
    shown = [f"{name} {url}" for name, url in urls.items() if url]
    print(f"Tunnels   {', '.join(shown) if shown else 'none'}")
    provider = cfg.get("provider") or {}
    print(f"Provider  {provider.get('preset') or 'off'}  key {'saved' if provider.get('has_api_key') else 'not set'}")
    if active:
        print(f"Project   {active.get('name')}  ({len(active.get('agents') or [])} agents)")
    else:
        print("Project   none")
    pending = state.get("pending") or []
    print(f"Approvals {len(pending)}")
    return 0


def cmd_browse(client: Client, args) -> int:
    payload = client.call("POST", "/api/dialog/folder", {"initial": args.initial or ""}, timeout=200)
    if payload.get("cancelled") or not payload.get("path"):
        print("No folder selected.")
        return 0
    print(payload["path"])
    return 0


def cmd_start(client: Client, args) -> int:
    body = {
        "folder": args.folder,
        "goal": args.goal or "",
        "agents": args.agents,
        "separate": bool(args.separate),
        "run_local": bool(args.run),
        "tunnel": not args.no_tunnel,
        "folders": list(args.agent_folder or []),
    }
    payload = client.call("POST", "/api/home/start", body, timeout=60)
    print(f"Project {payload.get('project_id')}")
    rows = projects(client)
    row = next((item for item in rows if item.get("id") == payload.get("project_id")), None)
    if row:
        print_project_line(row)
        for agent in row.get("agents") or []:
            print(f"    {agent.get('name')}  {agent.get('root')}")
    if payload.get("connection"):
        print("")
        print(payload["connection"])
    return 0


def cmd_projects(client: Client, _args) -> int:
    rows = projects(client)
    if not rows:
        print("No projects yet. Run: op start --folder DIR --goal \"...\" --no-tunnel")
        return 0
    for row in rows:
        print_project_line(row)
    return 0


def cmd_use(client: Client, args) -> int:
    row = pick_project(projects(client), args.name)
    client.call("POST", f"/api/projects/{row['id']}/select")
    print(f"Active project: {row.get('name')}")
    print(row.get("root"))
    return 0


def cmd_goal(client: Client, args) -> int:
    row = pick_project(projects(client), args.project)
    action = args.goal_cmd or "show"
    if action == "show":
        print(row.get("goal") or "(empty)")
        return 0
    if action == "set":
        text = args.text or ""
        if args.file:
            text = Path(args.file).expanduser().read_text(encoding="utf-8")
        if not text.strip():
            raise CliError("Give the goal with --text or --file.")
        client.call("POST", f"/api/projects/{row['id']}/goal", {"goal": text})
        print("Goal saved.")
        return 0
    if action == "draft":
        payload = client.call(
            "POST", f"/api/projects/{row['id']}/draft-goal",
            {"hint": args.hint or ""}, timeout=90,
        )
        if payload.get("mode") == "connection":
            print(payload.get("connection") or "")
            return 0
        print(payload.get("goal") or "Draft saved.")
        return 0
    raise CliError("Use: op goal, op goal set, or op goal draft.")


def cmd_agents(client: Client, args) -> int:
    row = pick_project(projects(client), args.project)
    action = args.agents_cmd or "list"
    if action == "list":
        for agent in row.get("agents") or []:
            print(f"{agent.get('name')}  {agent.get('status') or 'idle'}")
            print(f"    {agent.get('root')}")
            if agent.get("last_step"):
                print(f"    {agent.get('last_step')}")
        return 0
    if action == "set":
        body = {
            "count": args.count,
            "separate": bool(args.separate),
            "folders": list(args.agent_folder or []),
        }
        client.call("POST", f"/api/projects/{row['id']}/agents", body)
        print(f"Agents set to {args.count}.")
        return 0
    if action == "run":
        client.call("POST", f"/api/projects/{row['id']}/start", {}, timeout=30)
        print("Agents started with the saved provider.")
        return 0
    if action == "stop":
        client.call("POST", f"/api/projects/{row['id']}/stop")
        print("Agents stopped. The server is still up.")
        return 0
    raise CliError("Use: op agents, op agents set, op agents run, or op agents stop.")


def cmd_activity(client: Client, args) -> int:
    row = pick_project(projects(client), args.project)
    agent = pick_agent(row, args.agent)
    steps = list(row.get("steps") or [])
    if agent:
        steps = [step for step in steps if step.get("agent_id") == agent.get("id") or step.get("agent") == agent.get("name")]
    label = agent.get("name") if agent else "all agents"
    print(f"{row.get('name')}  {label}  steps: {len(steps)}")
    if not steps:
        print("No steps yet.")
        return 0
    for step in steps[-int(args.limit):]:
        who = step.get("agent") or step.get("agent_id") or "openpath"
        print(f"{who}: {step.get('text') or step.get('step') or ''}")
    return 0


def cmd_board(client: Client, args) -> int:
    row = pick_project(projects(client), args.project)
    if args.board_cmd == "say":
        if not (args.text or "").strip():
            raise CliError("Give the message with --text.")
        client.call("POST", f"/api/projects/{row['id']}/say", {"body": args.text, "to": args.to or "all"})
        print("Sent.")
        return 0
    messages = list(row.get("messages") or [])
    print(f"{row.get('name')}  messages: {len(messages)}")
    for item in messages[-int(args.limit):]:
        who = item.get("from") or item.get("agent") or "operator"
        print(f"{who} -> {item.get('to') or 'all'}: {item.get('body') or item.get('text') or ''}")
    return 0


def cmd_connection(client: Client, args) -> int:
    row = pick_project(projects(client), args.project)
    data = client.call("GET", "/api/projects")
    block = data.get("connection") or ""
    agent = pick_agent(row, args.agent)
    if agent and agent.get("token"):
        text = (
            f"Project: {row.get('name')}\n"
            f"Agent: {agent.get('name')}\n"
            f"Folder: {agent.get('root')}\n"
            f"URL: {client.base}\n"
            f"Token: {agent.get('token')}\n"
        )
    else:
        text = (block or "No connection text yet.") + ("\n" if block and not str(block).endswith("\n") else "")
    if args.out:
        Path(args.out).expanduser().write_text(text, encoding="utf-8")
        print(args.out)
    print(text, end="" if text.endswith("\n") else "\n")
    return 0


def cmd_access(client: Client, args) -> int:
    state = client.call("GET", "/api/state")
    current = ((state.get("config") or {}).get("access")) or "folder"
    if not args.level:
        print(current)
        return 0
    level = args.level.lower()
    if level not in ("folder", "full"):
        raise CliError("Access is folder or full.")
    if level == "full" and not confirm(args, "full", "Full access lets this process use paths outside the project folder. Disk-wipe commands stay blocked."):
        print("Left as " + current)
        return 1
    client.call("POST", "/api/config/update", {"access": level})
    print(f"Access is {level}.")
    return 0


def cmd_admin(client: Client, _args) -> int:
    payload = client.call("POST", "/api/system/elevate", {})
    if payload.get("already"):
        print("This process is already Administrator.")
        return 0
    if payload.get("restarting"):
        print("Windows is asking for Administrator. This window will close if you accept.")
        return 0
    print(payload.get("info") or payload.get("error") or "Elevation is only done on Windows.")
    return 0


def cmd_mode(client: Client, args) -> int:
    mode = MODES.get(args.name)
    if not mode:
        raise CliError("Mode is full, hybrid, or strict.")
    client.call("POST", "/api/config/update", {"mode": mode})
    print(mode)
    return 0


def cmd_provider(client: Client, args) -> int:
    if args.provider_cmd != "set":
        state = client.call("GET", "/api/state")
        provider = (state.get("config") or {}).get("provider") or {}
        for key in ("preset", "base_url", "model", "concurrency", "step_budget", "has_api_key"):
            if key in provider:
                print(f"{key}: {provider.get(key)}")
        return 0
    body: dict = {}
    if args.preset:
        body["preset"] = args.preset
    if args.base_url:
        body["base_url"] = args.base_url
    if args.model:
        body["model"] = args.model
    if args.concurrency is not None:
        body["concurrency"] = args.concurrency
    if args.steps is not None:
        body["step_budget"] = args.steps
    if args.key:
        body["api_key"] = args.key
    if not body:
        raise CliError("Pass --preset, --key, --model, --base-url, --concurrency, or --steps.")
    saved = client.call("POST", "/api/config/update", {"provider": body})
    prov = ((saved.get("config") or {}).get("provider") or {})
    if "step_budget" in body and int(prov.get("step_budget", -1)) != int(body["step_budget"]):
        raise CliError("The step budget was not saved.")
    if "concurrency" in body and int(prov.get("concurrency", -1)) != int(body["concurrency"]):
        raise CliError("The concurrency was not saved.")
    print("Provider saved. The key is not printed.")
    return 0


def cmd_tunnel(client: Client, args) -> int:
    action = args.tunnel_cmd or "status"
    if action == "status":
        state = client.call("GET", "/api/state")
        tunnels = state.get("tunnels") or {}
        for name in ("cloudflare", "ngrok"):
            info = tunnels.get(name) or {}
            print(f"{name}: {info.get('status') or 'off'}  {info.get('url') or ''}")
        return 0
    if action == "url":
        client.call("POST", "/api/tunnel/control", {"action": "set_custom_url", "value": args.value or ""})
        print("Custom URL saved.")
        return 0
    if action == "token":
        if not args.value:
            raise CliError("Pass the ngrok authtoken after token.")
        client.call("POST", "/api/tunnel/control", {"action": "save_authtoken", "value": args.value})
        print("Ngrok token saved. It is not printed.")
        return 0
    if action in ("start", "stop", "restart", "ping", "install"):
        if args.provider not in ("cloudflare", "ngrok"):
            raise CliError("Name cloudflare or ngrok.")
        if action == "start" and not confirm(args, "start", "This publishes a public address to the local server."):
            print("Not started.")
            return 1
        if action == "install" and not confirm(args, "install", "This runs the installer command for that tunnel program."):
            print("Not installed.")
            return 1
        payload = client.call("POST", "/api/tunnel/control", {"action": action, "provider": args.provider}, timeout=60)
        if action == "ping":
            probe = payload.get("probe") or {}
            print(f"{args.provider}: {probe.get('ok', probe.get('status'))}  {probe.get('url') or probe.get('error') or ''}")
            return 0
        if action == "install":
            print(payload.get("command") or "Installer started.")
            return 0
        info = payload.get("tunnel") or {}
        print(f"{args.provider}: {info.get('status') or action}  {info.get('url') or ''}")
        return 0
    raise CliError("Use status, start, stop, restart, ping, install, url, or token.")


def cmd_crush(client: Client, args) -> int:
    if not confirm(args, "stop", "This stops tunnels, drops sessions, and locks the folder."):
        print("Not crushed.")
        return 1
    client.call("POST", "/api/system/crush", {})
    print("Crushed. Unlock with: op rearm")
    return 0


def cmd_rearm(client: Client, _args) -> int:
    client.call("POST", "/api/system/rearm", {})
    print("Rearmed.")
    return 0


def cmd_exec(client: Client, args) -> int:
    parts = [part for part in (args.command or []) if part != "--"]
    if not parts:
        raise CliError("Pass a command. Example: op exec -- git status")
    body = {"cmd": " ".join(parts), "cwd": args.cwd or ".", "background": bool(args.background)}
    if args.timeout is not None:
        body["timeout"] = args.timeout
    payload = client.call("POST", "/api/ui/exec", body, timeout=max(30, float(args.timeout or 30) + 5))
    if payload.get("status") == "PENDING":
        print(payload.get("message") or "Waiting for approval.")
        if payload.get("task_id"):
            print(payload["task_id"])
        return 0
    task_id = payload.get("task_id")
    if payload.get("status") == "RUNNING" and task_id:
        deadline = time.time() + float(args.timeout or 60) + 10
        while time.time() < deadline:
            task = client.call("GET", f"/api/tasks/{task_id}")
            info = task.get("task") or {}
            if info.get("status") not in ("RUNNING", "PENDING", "", None):
                payload = info
                break
            time.sleep(0.2)
        else:
            raise CliError(f"Still running. Task {task_id}.")
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    text = str(result.get("stdout") or payload.get("stdout") or "")
    err = str(result.get("stderr") or payload.get("stderr") or "")
    if text:
        print(redact(text), end="" if text.endswith("\n") else "\n")
    if err:
        print(redact(err), end="" if err.endswith("\n") else "\n")
    if result.get("exit_code") is not None:
        print(f"exit {result.get('exit_code')}")
    elif result.get("pid"):
        print(f"pid {result.get('pid')}")
    elif payload.get("error"):
        print(payload.get("error"))
    return 0


def cmd_approvals(client: Client, args) -> int:
    if args.approvals_cmd == "approve":
        client.call("POST", f"/api/tasks/{args.task_id}/approve", {"whitelist": bool(args.whitelist)})
        print("Approved.")
        return 0
    if args.approvals_cmd == "reject":
        client.call("POST", f"/api/tasks/{args.task_id}/reject", {"reason": args.reason or ""})
        print("Rejected.")
        return 0
    state = client.call("GET", "/api/state")
    pending = state.get("pending") or []
    if not pending:
        print("No approvals waiting.")
        return 0
    for item in pending:
        print(f"{item.get('id')}  {item.get('type') or item.get('kind') or ''}  {item.get('target') or item.get('command') or ''}")
    return 0


def cmd_git(client: Client, args) -> int:
    action = args.git_cmd or "status"
    if action == "status":
        data = client.call("GET", "/api/git/status")
        if not data.get("is_repo"):
            print("This folder is not a git repository.")
            return 0
        print(f"{data.get('branch') or ''}  {data.get('head_short') or ''}")
        print(f"dirty: {data.get('dirty_count', 0)}")
        for item in (data.get("dirty") or [])[:40]:
            print(f"  {item.get('status')}  {item.get('path')}")
        return 0
    if action == "snapshot":
        client.call("POST", "/api/git/snapshot", {"message": args.message or "openpath snapshot"})
        print("Snapshot saved.")
        return 0
    if action == "show":
        data = client.call("GET", "/api/git/show", query={"commit": args.commit})
        print(data.get("subject") or "(no subject)")
        print(data.get("hash") or args.commit)
        for item in data.get("files") or []:
            print(f"  {item.get('status')}  {item.get('path')}")
        return 0
    if action == "rollback":
        if not confirm(args, "rollback", f"This restores the folder to {args.commit}."):
            print("Not rolled back.")
            return 1
        client.call("POST", "/api/git/rollback", {"commit": args.commit, "clean": not args.keep})
        print("Rolled back.")
        return 0
    if action == "prune":
        if not confirm(args, "prune", "This removes old OpenPath snapshot refs."):
            print("Not pruned.")
            return 1
        client.call("POST", "/api/git/prune", {})
        print("Pruned.")
        return 0
    raise CliError("Use status, snapshot, show, rollback, or prune.")


def cmd_audit(client: Client, args) -> int:
    action = args.audit_cmd or "list"
    if action == "export":
        raw = client.bytes("/api/audit/export", {"format": args.format, "q": args.q or "", "category": args.category})
        Path(args.out).expanduser().write_bytes(raw)
        print(args.out)
        return 0
    if action == "show":
        data = client.call("GET", f"/api/audit/{int(args.event_id)}")
        event = data.get("event") or data
        print(redact(json.dumps(event, indent=2, default=str)[:4000]))
        return 0
    if action == "recheck":
        data = client.call("POST", f"/api/audit/{int(args.event_id)}/recheck", {})
        print("allowed" if data.get("allowed") else "blocked")
        for line in data.get("verdicts") or []:
            print(line)
        return 0
    if action == "clear":
        if not confirm(args, "clear", "This deletes the audit rows on this computer."):
            print("Not cleared.")
            return 1
        client.call("POST", "/api/audit/clear", {})
        print("Audit cleared.")
        return 0
    data = client.call("GET", "/api/audit", query={"q": args.q or "", "category": args.category, "limit": args.limit})
    events = data.get("events") or []
    print(f"events: {len(events)}")
    for event in events[: int(args.limit)]:
        print(f"{event.get('id')}  {event.get('type')}  {event.get('decision')}  {event.get('target')}")
    return 0


def cmd_config(client: Client, args) -> int:
    if args.config_cmd == "reset":
        if not confirm(args, "reset", "This restores OpenPath settings. The token changes."):
            print("Not reset.")
            return 1
        client.call("POST", "/api/config/reset", {})
        print("Settings reset. Run op connection for the new token.")
        return 0
    if args.config_cmd == "set":
        key, raw = args.key, args.value
        value = parse_value(raw)
        if key in PERM_KEYS:
            body = {"permissions": {PERM_KEYS[key]: bool(value)}}
        elif key == "mode":
            body = {"mode": MODES.get(str(value), str(value))}
        else:
            body = {key: value}
        saved = client.call("POST", "/api/config/update", body)
        if not (saved.get("changed") or []):
            raise CliError(f"{key} is not a setting OpenPath accepts.")
        print(f"{key} saved.")
        return 0
    state = client.call("GET", "/api/state")
    cfg = dict(state.get("config") or {})
    cfg.pop("token", None)
    print(redact(json.dumps(cfg, indent=2, default=str)))
    return 0


def cmd_validate(client: Client, args) -> int:
    data = client.call("GET", "/api/fs/validate", query={"path": args.path})
    print("ok" if data.get("ok") else "no")
    if data.get("path"):
        print(data["path"])
    if data.get("error"):
        print(data["error"])
    for warning in data.get("warnings") or []:
        print(warning)
    return 0 if data.get("ok") else 1


def cmd_files(client: Client, args) -> int:
    if args.files_cmd == "cat":
        data = client.call("GET", "/api/ui/file", query={"path": args.path})
        print(data.get("content") or "")
        return 0
    data = client.call("GET", "/api/ui/tree", query={"path": args.path or ".", "depth": args.depth})
    tree = data.get("tree") or data.get("entries") or data
    print(redact(json.dumps(tree, indent=2)[:8000]))
    return 0


def cmd_processes(client: Client, args) -> int:
    if args.processes_cmd == "output":
        data = client.call("GET", f"/api/exec/output/{int(args.pid)}")
        print(redact(str(data.get("output") or data.get("text") or "")))
        return 0
    if args.processes_cmd == "kill":
        client.call("POST", f"/api/exec/kill/{int(args.pid)}", {})
        print(f"Stopped {args.pid}.")
        return 0
    data = client.call("GET", "/api/exec/processes")
    rows = data.get("processes") or []
    if not rows:
        print("No commands started by OpenPath.")
        return 0
    for row in rows:
        print(f"{row.get('pid')}  {'running' if row.get('alive') else 'done'}  {row.get('cmd') or row.get('command') or ''}")
    return 0


def cmd_check(client: Client, _args) -> int:
    data = client.call("POST", "/api/selftest", {}, timeout=30)
    for row in data.get("results") or []:
        print(f"{row.get('provider')}: {row.get('ok', row.get('status'))}  {row.get('url') or row.get('error') or ''}")
    return 0


def cmd_log(client: Client, args) -> int:
    state = client.call("GET", "/api/state")
    rows = list(state.get("logs") or [])[-int(args.limit):]
    if not rows:
        print("No log lines yet.")
        return 0
    for row in rows:
        print(f"{row.get('stream')}: {redact(str(row.get('text') or ''))}")
    return 0


def cmd_rotate(client: Client, args) -> int:
    if not confirm(args, "rotate", "This replaces the main connection token. Agent tokens stay."):
        print("Not rotated.")
        return 1
    data = client.call("POST", "/api/system/rotate-token", {})
    token = data.get("token") or ""
    print("New token (shown once):")
    print(token)
    return 0


def cmd_sdk(client: Client, args) -> int:
    raw = client.bytes("/api/sdk")
    if args.out:
        Path(args.out).expanduser().write_bytes(raw)
        print(args.out)
        return 0
    print(raw.decode("utf-8", "replace"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="op", description="OpenPath command line. Run with no arguments for the short guide.")
    parser.add_argument("--base", help="Server address. Default: the server this program started, or http://127.0.0.1:8000")
    parser.add_argument("--data", help="Folder for config and the server note. Default: next to this program")
    parser.add_argument("--version", action="store_true", help="Print the version and exit")
    sub = parser.add_subparsers(dest="cmd")

    up = sub.add_parser("up", help="Start the local server")
    up.add_argument("--host", default="127.0.0.1")
    up.add_argument("--port", type=int, default=8000)
    up.add_argument("--workspace")
    up.add_argument("--mode", choices=["full", "hybrid", "strict"])
    up.add_argument("--tunnel", choices=["none", "cloudflare", "ngrok", "both"])
    up.add_argument("--rotate-token", action="store_true")
    up.add_argument("--open", action="store_true", help="Open the dashboard in the browser")
    up.set_defaults(func=cmd_up, needs_client=False)

    down = sub.add_parser("down", help="Stop the server this program started")
    down.set_defaults(func=cmd_down, needs_client=False)

    sub.add_parser("status", help="Show mode, folder, access, and the active project").set_defaults(func=cmd_status, needs_client=True)

    browse = sub.add_parser("browse", help="Open the system folder window and print the folder you pick")
    browse.add_argument("--initial", default="")
    browse.set_defaults(func=cmd_browse, needs_client=True)

    start = sub.add_parser("start", help="Create or update a project the way Home Start does")
    start.add_argument("--folder", required=True)
    start.add_argument("--goal", default="")
    start.add_argument("--agents", type=int, default=1)
    start.add_argument("--separate", action="store_true")
    start.add_argument("--agent-folder", action="append", default=[])
    start.add_argument("--run", action="store_true", help="Also start the local model runner")
    start.add_argument("--no-tunnel", action="store_true", help="Do not open a public tunnel")
    start.set_defaults(func=cmd_start, needs_client=True)

    sub.add_parser("projects", help="List projects").set_defaults(func=cmd_projects, needs_client=True)
    use = sub.add_parser("use", help="Select the active project by name or id")
    use.add_argument("name")
    use.set_defaults(func=cmd_use, needs_client=True)

    goal = sub.add_parser("goal", help="Show, replace, or draft the goal")
    goal.add_argument("--project")
    goal_sub = goal.add_subparsers(dest="goal_cmd")
    goal_sub.add_parser("show", help="Print the goal")
    goal_set = goal_sub.add_parser("set", help="Replace the goal")
    goal_set.add_argument("--text")
    goal_set.add_argument("--file")
    goal_draft = goal_sub.add_parser("draft", help="Draft a goal with the saved provider")
    goal_draft.add_argument("--hint", default="")
    goal.set_defaults(func=cmd_goal, needs_client=True)

    agents = sub.add_parser("agents", help="List agents, set folders, run, or stop")
    agents.add_argument("--project")
    agents_sub = agents.add_subparsers(dest="agents_cmd")
    agents_sub.add_parser("list")
    agents_set = agents_sub.add_parser("set")
    agents_set.add_argument("--count", type=int, required=True)
    agents_set.add_argument("--separate", action="store_true")
    agents_set.add_argument("--agent-folder", action="append", default=[])
    agents_sub.add_parser("run")
    agents_sub.add_parser("stop")
    agents.set_defaults(func=cmd_agents, needs_client=True)

    activity = sub.add_parser("activity", help="Show every agent's steps, or one agent's")
    activity.add_argument("--project")
    activity.add_argument("--agent", default="all")
    activity.add_argument("--limit", type=int, default=40)
    activity.set_defaults(func=cmd_activity, needs_client=True)

    board = sub.add_parser("board", help="Show or send shared messages")
    board.add_argument("--project")
    board.add_argument("--limit", type=int, default=40)
    board_sub = board.add_subparsers(dest="board_cmd")
    say = board_sub.add_parser("say")
    say.add_argument("--text", required=True)
    say.add_argument("--to", default="all")
    board.set_defaults(func=cmd_board, needs_client=True)

    connection = sub.add_parser("connection", help="Print the connection text, including tokens")
    connection.add_argument("--project")
    connection.add_argument("--agent")
    connection.add_argument("--out", help="Also write the text to this file")
    connection.set_defaults(func=cmd_connection, needs_client=True)

    access = sub.add_parser("access", help="Show or set folder / full access")
    access.add_argument("level", nargs="?", choices=["folder", "full"])
    access.add_argument("--yes", action="store_true")
    access.set_defaults(func=cmd_access, needs_client=True)

    sub.add_parser("admin", help="Windows: restart this server as Administrator").set_defaults(func=cmd_admin, needs_client=True)

    mode = sub.add_parser("mode", help="Set full, hybrid, or strict")
    mode.add_argument("name")
    mode.set_defaults(func=cmd_mode, needs_client=True)

    provider = sub.add_parser("provider", help="Show or save the local model settings")
    provider_sub = provider.add_subparsers(dest="provider_cmd")
    provider_set = provider_sub.add_parser("set")
    provider_set.add_argument("--preset", choices=["openai", "grok"])
    provider_set.add_argument("--key")
    provider_set.add_argument("--model")
    provider_set.add_argument("--base-url", dest="base_url")
    provider_set.add_argument("--concurrency", type=int)
    provider_set.add_argument("--steps", type=int)
    provider.set_defaults(func=cmd_provider, needs_client=True)

    tunnel = sub.add_parser("tunnel", help="Show or control Cloudflare and ngrok")
    tunnel_sub = tunnel.add_subparsers(dest="tunnel_cmd")
    for name in ("start", "stop", "restart", "ping", "install"):
        item = tunnel_sub.add_parser(name)
        item.add_argument("provider", choices=["cloudflare", "ngrok"])
        if name in ("start", "install"):
            item.add_argument("--yes", action="store_true")
    url = tunnel_sub.add_parser("url")
    url.add_argument("value", nargs="?", default="")
    token = tunnel_sub.add_parser("token")
    token.add_argument("value")
    tunnel.set_defaults(func=cmd_tunnel, needs_client=True)

    crush = sub.add_parser("crush", help="Stop tunnels and lock the folder")
    crush.add_argument("--yes", action="store_true")
    crush.set_defaults(func=cmd_crush, needs_client=True)
    sub.add_parser("rearm", help="Unlock after crush").set_defaults(func=cmd_rearm, needs_client=True)

    execute = sub.add_parser("exec", help="Run a command in the active folder")
    execute.add_argument("--cwd", default=".")
    execute.add_argument("--background", action="store_true")
    execute.add_argument("--timeout", type=float)
    execute.add_argument("command", nargs=argparse.REMAINDER)
    execute.set_defaults(func=cmd_exec, needs_client=True)

    approvals = sub.add_parser("approvals", help="List, approve, or reject waiting tasks")
    approvals_sub = approvals.add_subparsers(dest="approvals_cmd")
    approve = approvals_sub.add_parser("approve")
    approve.add_argument("task_id")
    approve.add_argument("--whitelist", action="store_true")
    reject = approvals_sub.add_parser("reject")
    reject.add_argument("task_id")
    reject.add_argument("--reason", default="")
    approvals.set_defaults(func=cmd_approvals, needs_client=True)

    git = sub.add_parser("git", help="Git status, snapshot, show, rollback, prune")
    git.add_argument("--yes", action="store_true")
    git_sub = git.add_subparsers(dest="git_cmd")
    snap = git_sub.add_parser("snapshot")
    snap.add_argument("--message", default="openpath snapshot")
    show = git_sub.add_parser("show")
    show.add_argument("commit")
    back = git_sub.add_parser("rollback")
    back.add_argument("commit")
    back.add_argument("--keep", action="store_true", help="Do not discard extra files")
    git_sub.add_parser("prune")
    git.set_defaults(func=cmd_git, needs_client=True)

    audit = sub.add_parser("audit", help="List, show, export, or clear the audit log")
    audit.add_argument("--q", default="")
    audit.add_argument("--category", default="all")
    audit.add_argument("--limit", type=int, default=30)
    audit.add_argument("--yes", action="store_true")
    audit_sub = audit.add_subparsers(dest="audit_cmd")
    audit_show = audit_sub.add_parser("show")
    audit_show.add_argument("event_id")
    audit_recheck = audit_sub.add_parser("recheck")
    audit_recheck.add_argument("event_id")
    export = audit_sub.add_parser("export")
    export.add_argument("--out", required=True)
    export.add_argument("--format", choices=["json", "csv"], default="json")
    audit_sub.add_parser("clear")
    audit.set_defaults(func=cmd_audit, needs_client=True)

    config = sub.add_parser("config", help="Show or change settings")
    config.add_argument("--yes", action="store_true")
    config_sub = config.add_subparsers(dest="config_cmd")
    config_set = config_sub.add_parser("set")
    config_set.add_argument("key")
    config_set.add_argument("value")
    config_sub.add_parser("reset")
    config.set_defaults(func=cmd_config, needs_client=True)

    files = sub.add_parser("files", help="Show the folder tree or one file")
    files.add_argument("--path", default=".")
    files.add_argument("--depth", type=int, default=2)
    files_sub = files.add_subparsers(dest="files_cmd")
    cat = files_sub.add_parser("cat")
    cat.add_argument("path")
    files.set_defaults(func=cmd_files, needs_client=True)

    validate = sub.add_parser("validate", help="Check that a folder can be a project folder")
    validate.add_argument("path")
    validate.set_defaults(func=cmd_validate, needs_client=True)

    processes = sub.add_parser("processes", help="Commands OpenPath started")
    processes_sub = processes.add_subparsers(dest="processes_cmd")
    output = processes_sub.add_parser("output")
    output.add_argument("pid")
    kill = processes_sub.add_parser("kill")
    kill.add_argument("pid")
    processes.set_defaults(func=cmd_processes, needs_client=True)

    sub.add_parser("check", help="Run the local self-test").set_defaults(func=cmd_check, needs_client=True)
    log = sub.add_parser("log", help="Recent server log lines")
    log.add_argument("--limit", type=int, default=40)
    log.set_defaults(func=cmd_log, needs_client=True)

    rotate = sub.add_parser("rotate", help="Replace the main connection token and print it once")
    rotate.add_argument("--yes", action="store_true")
    rotate.set_defaults(func=cmd_rotate, needs_client=True)

    sdk = sub.add_parser("sdk", help="Print or save openpath_client.py")
    sdk.add_argument("--out")
    sdk.set_defaults(func=cmd_sdk, needs_client=True)

    sub.add_parser("prompt", help="Show the AI agent guide link and a paste-ready prompt").set_defaults(func=cmd_prompt, needs_client=False)
    sub.add_parser("help", help="Show the short guide").set_defaults(func=None, needs_client=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--serve":
        return _serve(argv[1:])
    # A double-clicked op.exe has no arguments. Start the dashboard instead of
    # printing the guide and closing the window.
    if getattr(sys, "frozen", False) and not argv:
        try:
            return int(cmd_up(argparse.Namespace(
                data=None, host="127.0.0.1", port=8000, workspace=None,
                mode=None, tunnel=None, rotate_token=False, open=True,
            )) or 0)
        except CliError as exc:
            sys.stderr.write(str(exc) + "\n")
            return 1
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(VERSION)
        return 0
    if not args.cmd or args.cmd == "help":
        print(GUIDE.strip())
        return 0
    try:
        if not getattr(args, "needs_client", False):
            return int(args.func(args) or 0)
        client = Client(resolve_base(args))
        return int(args.func(client, args) or 0)
    except CliError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("Stopped.\n")
        return 130


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
