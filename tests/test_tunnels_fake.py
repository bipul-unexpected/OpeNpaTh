#!/usr/bin/env python3
"""
Tunnel manager test with FAKE cloudflared / ngrok binaries (no network needed).

The fakes print the same log lines the real tools print, so this verifies:
  * Cloudflare Quick Tunnel URL capture (https://xxxx.trycloudflare.com from stderr)
  * Ngrok URL capture from `--log stdout --log-format logfmt` output (url=https://xxxx.ngrok-free.app)
  * PRIMARY / FALLBACK ordering + injection into connection.md and the SDK
  * auto-reconnect after a crash
  * MASTER STOP & CRUSH severing both tunnel processes

    python tests/test_tunnels_fake.py
"""
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_WIN = os.name == "nt"

FAKE_CF = r'''
import sys, time
if len(sys.argv) > 1 and sys.argv[1] == "--version":
    print("cloudflared version 2026.1.0-fake"); sys.exit(0)
sys.stderr.write("2026-01-01T00:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...\n")
sys.stderr.write("2026-01-01T00:00:00Z INF +----------------------------------------------------+\n")
sys.stderr.write("2026-01-01T00:00:00Z INF |  https://brave-otter-sunset-quiet.trycloudflare.com |\n")
sys.stderr.write("2026-01-01T00:00:00Z INF Registered tunnel connection connIndex=0 location=fra08\n")
sys.stderr.flush()
time.sleep(3600)
'''
FAKE_NGROK = r'''
import sys, time, os
if len(sys.argv) > 1 and sys.argv[1] == "--version":
    print("ngrok version 3.99.0-fake"); sys.exit(0)
marker = os.environ.get("FAKE_NGROK_MARKER")
print('t=2026-01-01T00:00:00+0000 lvl=info msg="starting web service" obj=web addr=127.0.0.1:4999', flush=True)
print('t=2026-01-01T00:00:00+0000 lvl=info msg="started tunnel" obj=tunnels name=command_line addr=http://127.0.0.1:8000 url=https://a1b2-203-0-113-7.ngrok-free.app', flush=True)
if marker and not os.path.exists(marker):
    open(marker, "w").write("crashed once")
    time.sleep(1.0); sys.exit(1)          # simulate one crash -> auto-reconnect
time.sleep(3600)
'''
PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"   -> {info}"))


def make_fake(dirpath, name, code):
    py = os.path.join(dirpath, name + "_impl.py")
    open(py, "w").write(code)
    if IS_WIN:
        path = os.path.join(dirpath, name + ".bat")
        open(path, "w").write(f'@"{sys.executable}" "{py}" %*\n')
    else:
        path = os.path.join(dirpath, name)
        open(path, "w").write(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


def main():
    tmp = tempfile.mkdtemp(prefix="op-tun-")
    data, ws, bins = (os.path.join(tmp, x) for x in ("data", "ws", "bin"))
    for d in (data, ws, bins):
        os.makedirs(d)
    cf = make_fake(bins, "cloudflared", FAKE_CF)
    ng = make_fake(bins, "ngrok", FAKE_NGROK)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    cfg = {"workspace": ws, "tunnel": {"cloudflared_path": cf, "ngrok_path": ng, "run_simultaneous": True,
                                       "auto_reconnect": True, "ngrok_authtoken": "fake-token"}}
    json.dump(cfg, open(os.path.join(data, "openpath_config.json"), "w"))
    env = dict(os.environ, OPENPATH_DATA_DIR=data, FAKE_NGROK_MARKER=os.path.join(tmp, "crashed"))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py"), "--port", str(port)], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(base + "/api/ping", timeout=1); break
            except Exception:
                time.sleep(0.25)
        key = re.search(r'UI_KEY\s*=\s*"([^"]+)"', urllib.request.urlopen(base + "/").read().decode()).group(1)

        def ui(method, path, body=None, raw=False):
            r = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                       headers={"X-OpenPath-UI-Key": key, "Content-Type": "application/json"})
            t = urllib.request.urlopen(r, timeout=30).read().decode()
            return t if raw else json.loads(t)

        print("\n[tunnels]")
        ui("POST", "/api/tunnel/control", {"action": "start", "provider": "cloudflare"})
        ui("POST", "/api/tunnel/control", {"action": "start", "provider": "ngrok"})
        st = None
        for _ in range(40):
            st = ui("GET", "/api/state")
            if st["tunnels"]["cloudflare"]["status"] == "online" and st["tunnels"]["ngrok"]["status"] == "online":
                break
            time.sleep(0.25)
        check("cloudflare URL captured", st["tunnels"]["cloudflare"]["url"] == "https://brave-otter-sunset-quiet.trycloudflare.com",
              st["tunnels"]["cloudflare"])
        check("ngrok URL captured", st["tunnels"]["ngrok"]["url"] == "https://a1b2-203-0-113-7.ngrok-free.app", st["tunnels"]["ngrok"])
        u = st["tunnels"]["urls"]
        check("primary = cloudflare, fallback = ngrok", u["primary"].endswith("trycloudflare.com") and u["fallback"].endswith("ngrok-free.app"), u)
        md = ui("GET", "/api/connection-md", raw=True)
        check("connection.md lists PRIMARY + FALLBACK", "| PRIMARY | Cloudflare Tunnel | https://brave-otter" in md and "| FALLBACK | Ngrok Tunnel |" in md)
        sdk = ui("GET", "/api/sdk", raw=True)
        check("SDK has injected primary/fallback", 'PRIMARY_URL = "https://brave-otter' in sdk and 'FALLBACK_URL = "https://a1b2' in sdk)
        check("ngrok authtoken masked in state", "fake-token" not in json.dumps(st["config"]))
        time.sleep(4.5)  # fake ngrok crashes once after 1s -> reconnect after 2s
        st = ui("GET", "/api/state")
        check("ngrok auto-reconnected after crash", st["tunnels"]["ngrok"]["status"] == "online" and st["tunnels"]["ngrok"]["restarts"] == 0
              and any("exited with code" in ln for ln in st["tunnels"]["ngrok"]["log_tail"]), st["tunnels"]["ngrok"]["status"])
        pids = [st["tunnels"][n]["pid"] for n in ("cloudflare", "ngrok")]
        rep = ui("POST", "/api/system/crush")["report"]
        # A Windows .bat tunnel is cmd + python + conhost, so the kill list is longer than 2.
        # Both providers must be in that list.
        severed = {item.get("tunnel") for item in rep["stages"][1].get("items", [])}
        check("crush severed both tunnels", severed >= {"cloudflare", "ngrok"} and rep["tunnels_severed"] >= 2,
              rep["stages"][1])
        time.sleep(1)
        import psutil  # noqa: E402
        check("tunnel processes are gone", not any(p and psutil.pid_exists(p) and psutil.Process(p).status() != psutil.STATUS_ZOMBIE for p in pids), pids)
        st = ui("GET", "/api/state")
        check("tunnels stopped after crush", st["tunnels"]["cloudflare"]["status"] == "stopped" and not st["tunnels"]["urls"]["primary"])
    finally:
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
