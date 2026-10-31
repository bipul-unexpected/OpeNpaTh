#!/usr/bin/env python3
"""
Example: a complete AI-style session against OpenPath using the zero-dependency SDK.

Run it on the same machine as OpenPath (uses the local URL) or anywhere with your tunnel URL:

    OPENPATH_TOKEN=op_live_... python examples/example_agent.py
    OPENPATH_URL=https://xxxx.trycloudflare.com OPENPATH_TOKEN=op_live_... python examples/example_agent.py

If OpenPath is in Smart Hybrid / Strict Approval mode, some steps will wait for you to click
"Approve" in the dashboard — that's expected.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from openpath_client import OpenPathClient, OpenPathError  # noqa: E402

op = OpenPathClient(base_url=os.environ.get("OPENPATH_URL") or "http://127.0.0.1:8000", agent="Example Agent")

info = op.handshake()
print("Mode:", info["mode"], "| Permissions:", info["permissions"])
print(op.tree(depth=2))

# 1. Checkpoint before changing anything
print("Snapshot:", op.git_snapshot("before example agent"))

# 2. Scaffold a tiny project in one atomic batch
op.batch_write({
    "demo/app.py": "from http.server import SimpleHTTPRequestHandler, HTTPServer\n"
                   "print('serving on 5577', flush=True)\n"
                   "HTTPServer(('127.0.0.1', 5577), SimpleHTTPRequestHandler).serve_forever()\n",
    "demo/README.md": "# Demo\nCreated by the OpenPath example agent.\n",
})

# 3. Small precise edit
op.patch_file("demo/README.md", "Created by", "Scaffolded by")
print(op.read_file("demo/README.md"))

# 4. Run a normal command (non-interactive env is injected automatically)
r = op.run_command("python --version")
print("exit", r["exit_code"], r["stdout"] or r["stderr"])

# 5. Start a dev server in the background, read its output, then stop it
srv = op.run_command("python demo/app.py", background=True)
time.sleep(1.5)
print("daemon output:\n", op.process_output(srv["pid"]))
print("processes:", [(p["pid"], p["cmd"], p["ports"]) for p in op.processes() if p["alive"]])
op.kill_pid(srv["pid"])

# 6. Policy errors are exceptions you can handle
try:
    op.read_file("../outside-the-jail.txt")
except OpenPathError as e:
    print("Blocked as expected:", e.status, e)

# 7. Clean up (asks for approval in Smart Hybrid)
op.delete_path("demo")
print("Done.")
