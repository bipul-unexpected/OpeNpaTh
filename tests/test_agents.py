#!/usr/bin/env python3
"""Agent lanes: separate folders, a shared goal, the message board, and a fake model API."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from openpath_client import OpenPathClient, OpenPathError  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok " if cond else "  FAIL ") + name + ("" if cond else f"   -> {info}"))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class UI:
    def __init__(self, base):
        self.base = base
        html = urllib.request.urlopen(base + "/").read().decode()
        import re
        m = re.search(r'UI_KEY\s*=\s*"([^"]+)"', html)
        assert m, "UI key not found"
        self.key = m.group(1)

    def req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"X-OpenPath-UI-Key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return {"_status": e.code, **json.loads(txt)}
            except ValueError:
                return {"_status": e.code, "error": txt}


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        seen = sum(1 for m in body.get("messages", []) if m.get("role") == "tool")
        if seen == 0:
            call = {"id": "c1", "type": "function", "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": "hello.txt", "content": "hello from agent\n"}),
            }}
        else:
            call = {"id": "c2", "type": "function", "function": {
                "name": "finish", "arguments": json.dumps({"summary": "wrote hello"}),
            }}
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [call]}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return


def main():
    data = tempfile.mkdtemp(prefix="op-agent-data-")
    ws = tempfile.mkdtemp(prefix="op-agent-ws-")
    extra = []
    port = free_port()
    fake_port = free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", fake_port), FakeModel)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    env = dict(os.environ, OPENPATH_DATA_DIR=data)
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py"), "--port", str(port), "--workspace", ws],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(base + "/api/ping", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        ui = UI(base)
        started = ui.req("POST", "/api/home/start", {
            "folder": ws, "goal": "build a note", "agents": 2, "separate": True,
            "run_local": False, "tunnel": False,
        })
        check("home start returns a connection", started.get("ok") and "Token:" in started.get("connection", ""), started)
        check("new install is full autonomous", ui.req("GET", "/api/state")["mode"] == "FULL_AUTO")
        proj = next(p for p in ui.req("GET", "/api/projects")["projects"] if p["id"] == started["project_id"])
        check("two agents in their own folders", len(proj["agents"]) == 2 and proj["agents"][0]["root"] != proj["agents"][1]["root"], proj["agents"])
        a, b = proj["agents"]
        ca = OpenPathClient(base_url=base, token=a["token"], agent="A", verbose=False, poll_interval=0.2)
        cb = OpenPathClient(base_url=base, token=b["token"], agent="B", verbose=False, poll_interval=0.2)
        check("both agents read the same goal", ca.goal() == "build a note" and cb.goal() == "build a note")
        ca.write_file("note.txt", "from-a\n")
        check("agent A wrote inside its folder", os.path.isfile(os.path.join(a["root"], "note.txt")))
        try:
            cb.read_file("../agent-1/note.txt")
            check("agent B cannot read agent A's folder", False)
        except OpenPathError as e:
            check("agent B cannot read agent A's folder", e.status == 403, e.status)
        try:
            ca.write_file("goal.md", "hijack\n")
            check("agent cannot rewrite goal.md", False)
        except OpenPathError as e:
            check("agent cannot rewrite goal.md", e.status == 403, e.status)
        try:
            ca.run_command("rm -rf /")
            check("blacklist still blocks in full autonomous", False)
        except OpenPathError as e:
            check("blacklist still blocks in full autonomous", e.status == 403, e.status)
        ca.say("I wrote note.txt", to="Agent 2")
        board = cb.inbox()
        check("agents share a message board", any(m.get("body") == "I wrote note.txt" and m.get("from") == "Agent 1" for m in board), board)
        import server as op
        check("folder dialog sentinel uses the parent", os.path.normcase(op._clean_picked(os.path.join(ws, "Select this folder"))) == os.path.normcase(ws))
        fresh = ui.req("GET", "/api/projects")
        proj = next(p for p in fresh["projects"] if p["id"] == started["project_id"])
        check("activity records the writing agent", any(s.get("agent") == "Agent 1" and "note.txt" in (s.get("text") or "") for s in (proj.get("steps") or [])), proj.get("steps"))
        fa_dir = tempfile.mkdtemp(prefix="op-a-")
        fb_dir = tempfile.mkdtemp(prefix="op-b-")
        ws2 = tempfile.mkdtemp(prefix="op-ws2-")
        outside = tempfile.mkdtemp(prefix="op-out-")
        extra.extend([fa_dir, fb_dir, ws2, outside])
        picked = ui.req("POST", "/api/home/start", {
            "folder": ws2, "goal": "use the folders I picked", "agents": 2,
            "separate": True, "folders": [fa_dir, fb_dir],
            "run_local": False, "tunnel": False,
        })
        proj2 = next(p for p in ui.req("GET", "/api/projects")["projects"] if p["id"] == picked["project_id"])
        roots = [os.path.normcase(a["root"]) for a in proj2["agents"]]
        want = [os.path.normcase(os.path.realpath(fa_dir)), os.path.normcase(os.path.realpath(fb_dir))]
        check("each agent uses the folder that was picked", roots == want, roots)
        wide = os.path.join(outside, "wide.txt")
        try:
            ca.write_file(wide, "nope\n")
            check("folder access refuses a path outside the agent", False)
        except OpenPathError as e:
            check("folder access refuses a path outside the agent", e.status == 403, e.status)
        ui.req("POST", "/api/config/update", {"access": "full"})
        check("full access is saved", ui.req("GET", "/api/state")["config"]["access"] == "full")
        ca.write_file(wide, "yes\n")
        check("full access can write the chosen outside folder", os.path.isfile(wide) and open(wide, encoding="utf-8").read() == "yes\n")
        try:
            ca.write_file(os.path.join(data, "openpath_config.json"), "{}\n")
            check("full access still protects OpenPath's own files", False)
        except OpenPathError as e:
            check("full access still protects OpenPath's own files", e.status == 403, e.status)
        try:
            ca.run_command("rm -rf /")
            check("blacklist still blocks with full access", False)
        except OpenPathError as e:
            check("blacklist still blocks with full access", e.status == 403, e.status)
        ui.req("POST", "/api/config/update", {"access": "folder"})
        ui.req("POST", "/api/config/update", {"provider": {
            "base_url": f"http://127.0.0.1:{fake_port}", "model": "fake", "api_key": "test-key",
            "concurrency": 2, "step_budget": 4,
        }})
        run = ui.req("POST", f"/api/projects/{proj['id']}/start")
        check("local runner accepted the fake provider", run.get("ok") and run.get("started") == 2, run)
        deadline = time.time() + 15
        while time.time() < deadline:
            if (os.path.isfile(os.path.join(a["root"], "hello.txt"))
                    and os.path.isfile(os.path.join(b["root"], "hello.txt"))):
                break
            time.sleep(0.2)
        fa, fb = os.path.join(a["root"], "hello.txt"), os.path.join(b["root"], "hello.txt")
        got = ""
        if os.path.isfile(fa) and os.path.isfile(fb):
            got = open(fa, encoding="utf-8").read() + "|" + open(fb, encoding="utf-8").read()
        check("fake model wrote hello.txt in each folder", got == "hello from agent\n|hello from agent\n", got or "files missing")
        state = ui.req("GET", "/api/state")
        masked = state["config"]["provider"]["api_key"]
        check("api key is masked in the dashboard", "test-key" not in masked and state["config"]["provider"]["has_api_key"])
        check("api key is not in the connection block", "test-key" not in state.get("connection", ""))
    finally:
        httpd.shutdown()
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(data, ignore_errors=True)
        shutil.rmtree(ws, ignore_errors=True)
        for d in extra:
            shutil.rmtree(d, ignore_errors=True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
