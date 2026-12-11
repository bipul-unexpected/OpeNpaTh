#!/usr/bin/env python3
"""
OpenPath end-to-end smoke test.

Starts a throw-away OpenPath server (temp data dir + temp workspace on a free port), then exercises the
real API with the real SDK: path jail, CRUD, diff/approval queue, the three execution modes, whitelist,
blacklist, background daemons, git snapshot/rollback, connection.md, token rotation and MASTER STOP & CRUSH.

    python tests/test_smoke.py            # exit code 0 = all passed
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from openpath_client import OpenPathClient, OpenPathError  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"   -> {info}"))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class UI:
    """Minimal dashboard client (local endpoints need the per-process UI key embedded in index.html)."""

    def __init__(self, base):
        self.base = base
        html = urllib.request.urlopen(base + "/").read().decode()
        m = re.search(r'UI_KEY\s*=\s*"([^"]+)"', html)
        assert m, "UI key not found in index.html"
        self.key = m.group(1)

    def req(self, method, path, body=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"X-OpenPath-UI-Key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                txt = resp.read().decode()
                return txt if raw else json.loads(txt)
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return {"_status": e.code, **json.loads(txt)}
            except ValueError:
                return {"_status": e.code, "error": txt}


def main():
    data_dir = tempfile.mkdtemp(prefix="op-data-")
    ws = tempfile.mkdtemp(prefix="op-ws-")
    port = free_port()
    env = dict(os.environ, OPENPATH_DATA_DIR=data_dir)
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
        token = json.load(open(os.path.join(data_dir, "openpath_config.json")))["token"]
        ui = UI(base)
        op = OpenPathClient(base_url=base, token=token, agent="SmokeTest", verbose=False, poll_interval=0.3)

        print("\n[1] Handshake & auth")
        hs = op.handshake()
        check("handshake returns workspace + mode", hs["workspace"]["path"] == os.path.realpath(ws)
              and hs["mode"] == "FULL_AUTO", hs)
        try:
            OpenPathClient(base_url=base, token="op_live_wrong", verbose=False).handshake()
            check("wrong token rejected", False, "no error")
        except OpenPathError as e:
            check("wrong token rejected (401)", e.status == 401, e.status)
        fo = OpenPathClient(urls=["http://127.0.0.1:9", base], token=token, verbose=False)
        check("SDK fails over from dead primary to fallback", fo.handshake()["ok"] and fo._active == 1)
        r = urllib.request.Request(base + "/api/state", headers={"X-OpenPath-UI-Key": "nope"})
        try:
            urllib.request.urlopen(r)
            check("UI endpoint without key rejected", False)
        except urllib.error.HTTPError as e:
            check("UI endpoint without key rejected (403)", e.code == 403, e.code)
        r = urllib.request.Request(base + "/api/state", headers={"X-OpenPath-UI-Key": ui.key,
                                                                 "X-Forwarded-For": "1.2.3.4"})
        try:
            urllib.request.urlopen(r)
            check("UI endpoint via tunnel (proxy header) rejected", False)
        except urllib.error.HTTPError as e:
            check("UI endpoint via tunnel (proxy header) rejected (403)", e.code == 403, e.code)

        print("\n[2] CRUD + path jail (SMART_HYBRID)")
        op.write_file("src/app.py", "print('hello')\n")
        check("write creates nested file", os.path.isfile(os.path.join(ws, "src", "app.py")))
        check("read returns content", op.read_file("src/app.py") == "print('hello')\n")
        op.patch_file("src/app.py", "hello", "patched")
        check("patch applied", "patched" in open(os.path.join(ws, "src", "app.py")).read())
        try:
            op.patch_file("src/app.py", "does-not-exist", "x")
            check("patch with missing search fails", False)
        except OpenPathError as e:
            check("patch with missing search fails (422)", e.status == 422, e.status)
        op.batch_write({"a.txt": "A", "b/c.txt": "C", "b/d/e.txt": "E"})
        check("batch writes 3 files", all(os.path.isfile(os.path.join(ws, p)) for p in ("a.txt", "b/c.txt", "b/d/e.txt")))
        names = [e["name"] for e in op.list_dir(".")]
        check("list_dir shows entries", "src" in names and "a.txt" in names, names)
        check("tree renders", "app.py" in op.tree(".", depth=3), op.tree("."))
        for bad in ("../outside.txt", "/etc/passwd", "src/../../x.txt"):
            try:
                op.read_file(bad)
                check(f"jail blocks {bad}", False)
            except OpenPathError as e:
                check(f"jail blocks {bad} (403)", e.status == 403, e.status)
        outside = tempfile.mkdtemp(prefix="op-outside-")
        open(os.path.join(outside, "secret.txt"), "w").write("s3cret")
        try:
            os.symlink(outside, os.path.join(ws, "escape"))
            try:
                op.read_file("escape/secret.txt")
                check("symlink escape blocked", False)
            except OpenPathError as e:
                check("symlink escape blocked (403)", e.status == 403, e.status)
        except (OSError, NotImplementedError):
            print("  (symlink test skipped)")
        try:
            op.write_file("keys/id_rsa", "x")
            check("protected pattern blocks write", False)
        except OpenPathError as e:
            check("protected pattern (id_rsa) blocks write (403)", e.status == 403, e.status)
        try:
            op.write_file(".git/config", "x")
            check(".git protected", False)
        except OpenPathError as e:
            check(".git protected (403)", e.status == 403, e.status)

        print("\n[3] Terminal + Safety Shield")
        r = op.run_command("echo hello-openpath")
        check("whitelisted echo auto-runs", r["exit_code"] == 0 and "hello-openpath" in r["stdout"], r)
        ui.req("POST", "/api/config/update", {"mode": "SMART_HYBRID"})
        pend = op.run_command("python3 --version && echo chained", wait=False)
        check("SMART_HYBRID queues non-whitelisted/chained cmd", pend.get("status") == "PENDING", pend)
        ui.req("POST", f"/api/tasks/{pend['task_id']}/reject", {"reason": "test"})
        for cmd in ("rm -rf /", "sudo shutdown -h now", "mkfs.ext4 /dev/sda1", "dd if=/dev/zero of=/dev/sda"):
            try:
                op.run_command(cmd)
                check(f"blacklist blocks: {cmd}", False)
            except OpenPathError as e:
                check(f"blacklist blocks: {cmd}", e.status == 403, e.status)
        try:
            op.run_command("cat ../../etc/passwd")
            check("path guard blocks ../ escape in command", False)
        except OpenPathError as e:
            check("path guard blocks ../ escape in command (403)", e.status == 403 and e.code == "jail", e.payload)

        print("\n[4] FULL_AUTO mode, CI env, timeout, background daemon")
        ui.req("POST", "/api/config/update", {"mode": "FULL_AUTO"})
        # Print the environment the runner injected. A bare $CI is empty in PowerShell,
        # and $env: is refused by the path guard, so ask Python. `py` is the Windows
        # launcher; python3 on this machine is the Microsoft Store alias and exits immediately.
        if os.name == "nt":
            env_cmd = 'py -3 -c "import os; print(\'CI=\'+os.environ.get(\'CI\',\'\')+\' NO_COLOR=\'+os.environ.get(\'NO_COLOR\',\'\'))"'
            tick = "py -3 -u -c \"import time; i=0\nwhile i<100:\n print('tick', i, flush=True); time.sleep(0.2); i+=1\""
        else:
            env_cmd = 'echo "CI=$CI NO_COLOR=$NO_COLOR"'
            tick = 'python3 -u -c "import time\nfor i in range(100): print(\'tick\', i, flush=True); time.sleep(0.2)"'
        r = op.run_command(env_cmd)
        check("CI=true & NO_COLOR=1 injected", "CI=true NO_COLOR=1" in r["stdout"], r["stdout"])
        r = op.run_command("sleep 5", timeout=1)
        check("timeout kills command", r["timed_out"] is True, r)
        r = op.run_command(tick, background=True)
        pid = r["pid"]
        time.sleep(1.2)
        check("background daemon listed", any(p["pid"] == pid and p["alive"] for p in op.processes()))
        check("background output streamed", "tick" in op.process_output(pid))
        op.kill_pid(pid)
        time.sleep(0.5)
        check("kill_pid terminates daemon", not any(p["pid"] == pid and p["alive"] for p in op.processes()))
        try:
            op.kill_pid(1)
            check("cannot kill unmanaged PID", False)
        except OpenPathError as e:
            check("cannot kill unmanaged PID (404)", e.status == 404, e.status)

        print("\n[5] MANUAL_APPROVAL queue, diff, edit-before-approve, reject")
        ui.req("POST", "/api/config/update", {"mode": "MANUAL_APPROVAL"})
        pend = op.write_file("src/app.py", "print('v2')\n", wait=False)
        check("write queued as PENDING", pend.get("status") == "PENDING", pend)
        st = ui.req("GET", "/api/state")
        task = next(t for t in st["pending"] if t["id"] == pend["task_id"])
        check("pending task carries unified diff", "-print('patched')" in task["preview"]["diff"]
              and "+print('v2')" in task["preview"]["diff"], task["preview"]["diff"])
        ui.req("POST", f"/api/tasks/{pend['task_id']}/approve", {"content": "print('edited by operator')\n"})
        res = op.wait_for_task(pend["task_id"], timeout=10)
        check("approved (edited) write applied", open(os.path.join(ws, "src/app.py")).read() == "print('edited by operator')\n", res)
        pend = op.run_command("echo queued", wait=False)
        check("exec queued as PENDING", pend.get("status") == "PENDING", pend)
        ui.req("POST", f"/api/tasks/{pend['task_id']}/approve", {"command": "echo approved-and-edited", "whitelist": True})
        res = op.wait_for_task(pend["task_id"], timeout=10)
        check("approved (edited) command ran", "approved-and-edited" in res.get("stdout", ""), res)
        cfg = ui.req("GET", "/api/state")["config"]
        check("approve+whitelist added command", "echo approved-and-edited" in cfg["whitelist"], cfg["whitelist"])
        pend = op.delete_path("a.txt", wait=False)
        ui.req("POST", f"/api/tasks/{pend['task_id']}/reject", {"reason": "nope"})
        try:
            op.wait_for_task(pend["task_id"], timeout=5)
            check("rejected task raises", False)
        except OpenPathError:
            check("rejected delete raises + file kept", os.path.exists(os.path.join(ws, "a.txt")))

        print("\n[6] Git Time Machine")
        ui.req("POST", "/api/config/update", {"mode": "FULL_AUTO"})
        snap = op.git_snapshot("before break")
        check("snapshot created (git init)", snap.get("created") and len(snap["hash"]) == 40, snap)
        op.write_file("src/app.py", "BROKEN\n")
        op.write_file("junk.tmp", "junk")
        rb = ui.req("POST", "/api/git/rollback", {})
        check("rollback restores file", open(os.path.join(ws, "src/app.py")).read() == "print('edited by operator')\n", rb)
        check("rollback cleans untracked", not os.path.exists(os.path.join(ws, "junk.tmp")))
        gs = ui.req("GET", "/api/git/status")
        check("safety ref created", len(gs["safety_refs"]) >= 1, gs.get("safety_refs"))

        print("\n[7] connection.md + SDK")
        md = ui.req("GET", "/api/connection-md", raw=True)
        check("connection.md contains token + SDK class", token in md and "class OpenPathClient" in md)
        sdk = ui.req("GET", "/api/sdk", raw=True)
        check("sdk has injected token", f'TOKEN = "{token}"' in sdk)
        compile(sdk, "openpath_client.py", "exec")
        check("injected sdk compiles", True)

        print("\n[8] Audit log")
        a = ui.req("GET", "/api/audit?category=blocked")
        check("blocked events recorded", a["counts"]["blocked"] >= 5 and all(e["status"] == "BLOCKED" for e in a["events"]),
              a["counts"])
        csv_txt = ui.req("GET", "/api/audit/export?format=csv", raw=True)
        check("CSV export", csv_txt.startswith("id,time,type"))

        print("\n[9] Token rotation + MASTER STOP & CRUSH + Rearm")
        new = ui.req("POST", "/api/system/rotate-token")["token"]
        try:
            op.handshake()
            check("old token invalid after rotation", False)
        except OpenPathError as e:
            check("old token invalid after rotation (401)", e.status == 401)
        op.token = new
        ui.req("POST", "/api/config/update", {"mode": "FULL_AUTO"})
        d = op.run_command("sleep 60", background=True)
        ui.req("POST", "/api/config/update", {"mode": "MANUAL_APPROVAL"})
        op.write_file("q.txt", "queued", wait=False)
        rep = ui.req("POST", "/api/system/crush")["report"]
        check("crush has 5 stages", len(rep["stages"]) == 5, rep)
        check("crush < 100 ms", rep["total_ms"] < 100, rep["total_ms"])
        check("crush killed daemon", any(k["pid"] == d["pid"] for k in rep["stages"][0]["items"]) or rep["processes_killed"] >= 1)
        check("crush purged queue", rep["tasks_purged"] >= 1, rep["tasks_purged"])
        try:
            op.handshake()
            check("API locked after crush", False)
        except OpenPathError as e:
            check("API rejects after crush (401: token rotated)", e.status in (401, 423), e.status)
        st = ui.req("GET", "/api/state")
        check("mode MANUAL + workspace locked", st["mode"] == "MANUAL_APPROVAL" and st["workspace"]["locked"] and st["crushed"])
        ra = ui.req("POST", "/api/system/rearm")
        op.token = ra["token"]
        check("rearm issues new working token", op.handshake()["ok"] is True)
    finally:
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(data_dir, ignore_errors=True)
        shutil.rmtree(ws, ignore_errors=True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED: " + ", ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()
