#!/usr/bin/env python3
"""
OpenPath Client — zero-dependency Python SDK for the OpenPath gateway.

Uses ONLY the Python standard library (urllib.request, urllib.error, json, time).
Drop this file (or just the class) into any AI sandbox or agent runtime that can make
outbound HTTPS requests, then:

    from openpath_client import OpenPathClient
    op = OpenPathClient(agent="Claude")      # URLs + token are baked in by connection.md
    op.handshake()
    print(op.run_command("git status")["stdout"])

Features
  * Automatic failover PRIMARY (Cloudflare) -> FALLBACK (Ngrok) -> extra URLs
  * Sends `ngrok-skip-browser-warning: true` so free Ngrok tunnels never show the interstitial
  * Commands run asynchronously on the host and are polled, so long builds never hit the
    ~100 s Cloudflare request limit and a timeout never causes a command to run twice
  * Automatic polling of tasks that are waiting for the operator's approval
  * Full surface: handshake, run_command, write_file, read_file, patch_file, batch_write,
    delete_path, list_dir, tree, stat, mkdir, git_status, git_snapshot, processes,
    process_output, kill_pid, task, wait_for_task, ping

Configuration precedence: constructor args > environment variables
(OPENPATH_URL, OPENPATH_FALLBACK_URL, OPENPATH_TOKEN) > values injected below.
"""
import base64
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

# --- injected by OpenPath when you download connection.md / openpath_client.py -------------
PRIMARY_URL = ""
FALLBACK_URL = ""
LOCAL_URL = "http://127.0.0.1:8000"
TOKEN = ""
# --------------------------------------------------------------------------------------------

__version__ = "1.2.0"
__all__ = ["OpenPathClient", "OpenPathError"]

# HTTP codes that mean "this tunnel/origin is unreachable" -> safe to try the next URL
_FAILOVER_HTTP = {502, 503, 521, 522, 523, 530}
_FINAL_STATES = {"DONE", "FAILED", "REJECTED", "EXPIRED", "PURGED", "BLOCKED"}


class OpenPathError(Exception):
    """Raised for blocked, rejected, failed or unreachable requests."""

    def __init__(self, message, status=None, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload or {}

    @property
    def code(self):
        return self.payload.get("code")


class OpenPathClient:
    """Tiny, dependency-free client for an OpenPath gateway."""

    def __init__(self, base_url=None, token=None, fallback_url=None, urls=None, agent="AI Agent",
                 timeout=60, poll_interval=2.0, approval_timeout=1800, verbose=True, include_local=False):
        if urls:
            candidates = list(urls)
        else:
            candidates = [base_url or os.environ.get("OPENPATH_URL") or PRIMARY_URL,
                          fallback_url or os.environ.get("OPENPATH_FALLBACK_URL") or FALLBACK_URL]
        if include_local or not any(candidates):
            candidates.append(os.environ.get("OPENPATH_LOCAL_URL") or LOCAL_URL)
        self.urls = []
        for u in candidates:
            u = (u or "").strip().rstrip("/")
            if u and u not in self.urls:
                self.urls.append(u)
        if not self.urls:
            raise OpenPathError("No OpenPath URL configured. Pass base_url=... or set OPENPATH_URL.")
        self.token = token or os.environ.get("OPENPATH_TOKEN") or TOKEN
        if not self.token:
            raise OpenPathError("No Bearer token configured. Pass token=... or set OPENPATH_TOKEN.")
        self.agent = agent
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.approval_timeout = approval_timeout
        self.verbose = verbose
        self.info = None
        self._active = 0

    # ------------------------------------------------------------------ transport
    def _say(self, msg):
        if self.verbose:
            print("[OpenPath] " + msg)

    def _headers(self):
        return {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "OpenPathClient/" + __version__,
            "ngrok-skip-browser-warning": "true",
            "X-OpenPath-Agent": self.agent,
        }

    def _request(self, method, path, body=None, params=None, timeout=None):
        if params:
            path = path + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode("utf-8") if body is not None else None
        order = self.urls[self._active:] + self.urls[:self._active]
        last_error = None
        for base in order:
            req = urllib.request.Request(base + path, data=data, method=method, headers=self._headers())
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                    self._active = self.urls.index(base)
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                if e.code in _FAILOVER_HTTP or "ERR_NGROK" in raw:
                    last_error = "HTTP %s from %s" % (e.code, base)
                    self._say("%s unavailable (HTTP %s) - trying next endpoint" % (base, e.code))
                    continue
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = {"error": raw[:800]}
                msg = payload.get("error") or payload.get("detail") or ("HTTP %s" % e.code)
                if not isinstance(msg, str):
                    msg = json.dumps(msg)
                raise OpenPathError(msg, e.code, payload)
            except urllib.error.URLError as e:
                if isinstance(e.reason, (socket.timeout, TimeoutError)):
                    raise OpenPathError("Request to %s timed out (not retried, to avoid running it twice)." % base)
                last_error = "%s: %s" % (base, e.reason)
                self._say("%s unreachable (%s) - trying next endpoint" % (base, e.reason))
                continue
            except (socket.timeout, TimeoutError):
                raise OpenPathError("Request to %s timed out (not retried, to avoid running it twice)." % base)
            except (ConnectionError, OSError) as e:
                last_error = "%s: %s" % (base, e)
                continue
        raise OpenPathError("All OpenPath endpoints are unreachable (%s). Last error: %s"
                            % (", ".join(self.urls), last_error))

    def _finish(self, resp, wait=True):
        status = resp.get("status")
        if status in ("PENDING", "RUNNING") and resp.get("task_id"):
            if not wait:
                return resp
            return self.wait_for_task(resp["task_id"])
        if status == "DONE":
            return resp.get("result", {})
        return resp

    # ------------------------------------------------------------------ tasks
    def task(self, task_id):
        """Return the raw task record (status, result, error)."""
        return self._request("GET", "/api/tasks/" + task_id).get("task", {})

    def wait_for_task(self, task_id, timeout=None):
        """Poll a PENDING/RUNNING task until it finishes. Returns the result or raises OpenPathError."""
        deadline = time.time() + (timeout or self.approval_timeout)
        announced = False
        while True:
            t = self.task(task_id)
            st = t.get("status")
            if st in _FINAL_STATES:
                if st == "DONE":
                    return t.get("result") or {}
                raise OpenPathError("Task %s %s: %s" % (task_id, st, t.get("error") or ""), payload=t)
            if st == "PENDING" and not announced:
                self._say("Waiting for the operator to approve: %s" % (t.get("summary") or task_id))
                announced = True
            if time.time() > deadline:
                raise OpenPathError("Timed out waiting for task %s (still %s)." % (task_id, st), payload=t)
            time.sleep(self.poll_interval)

    # ------------------------------------------------------------------ session
    def ping(self):
        return self._request("GET", "/api/ping")

    def handshake(self):
        """Call first. Returns OS, shell, workspace summary, mode, permissions and tunnel URLs."""
        self.info = self._request("GET", "/api/handshake")
        if self.verbose:
            ws = self.info.get("workspace", {})
            self._say("Connected to %s - workspace '%s' (%s files) - mode %s" % (
                self.info.get("host", {}).get("hostname"), ws.get("name"), ws.get("files"), self.info.get("mode")))
        return self.info

    # ------------------------------------------------------------------ terminal
    def run_command(self, cmd, cwd=".", background=False, timeout=None, shell=None, wait=True):
        """Run a shell command in the workspace.

        Returns {"stdout", "stderr", "exit_code", "duration_ms", ...}. With background=True returns
        {"pid", ...} immediately (use process_output / kill_pid). If the command needs approval the call
        blocks until the operator decides (wait=False returns the PENDING task instead).
        """
        body = {"cmd": cmd, "cwd": cwd, "background": bool(background), "wait": False}
        if timeout:
            body["timeout"] = timeout
        if shell:
            body["shell"] = shell
        return self._finish(self._request("POST", "/api/exec", body), wait)

    def run(self, cmd, **kwargs):
        """run_command() that also prints stdout/stderr — handy in notebooks."""
        r = self.run_command(cmd, **kwargs)
        if isinstance(r, dict):
            if r.get("stdout"):
                print(r["stdout"])
            if r.get("stderr"):
                print(r["stderr"])
            if "exit_code" in r and r["exit_code"] != 0:
                print("[exit code %s]" % r["exit_code"])
        return r

    def processes(self):
        return self._request("GET", "/api/exec/processes").get("processes", [])

    def process_output(self, pid, lines=200):
        """Tail of a background process' combined output (string)."""
        return self._request("GET", "/api/exec/output/%d" % int(pid), params={"lines": lines}).get("output", "")

    def kill_pid(self, pid):
        return self._request("POST", "/api/exec/kill/%d" % int(pid), {})

    # ------------------------------------------------------------------ files
    def _crud(self, body, wait=True):
        return self._finish(self._request("POST", "/api/crud", body), wait)

    def read_file(self, path, max_bytes=None):
        """Return the text content of a file (base64 string for binary files)."""
        r = self._crud({"op": "read", "path": path, "max_bytes": max_bytes})
        return r.get("content", "")

    def read_file_info(self, path, max_bytes=None, encoding="utf-8"):
        """Full read result: content, size, truncated, binary, encoding, mtime."""
        return self._crud({"op": "read", "path": path, "max_bytes": max_bytes, "encoding": encoding})

    def read_bytes(self, path):
        r = self._crud({"op": "read", "path": path, "encoding": "base64"})
        return base64.b64decode(r.get("content", ""))

    def write_file(self, path, content, wait=True):
        """Create or overwrite a file (parent folders are created automatically)."""
        if isinstance(content, (bytes, bytearray)):
            body = {"op": "write", "path": path, "content": base64.b64encode(bytes(content)).decode("ascii"),
                    "encoding": "base64"}
        else:
            body = {"op": "write", "path": path, "content": content}
        return self._crud(body, wait)

    def patch_file(self, path, search, replace, replace_all=False, wait=True):
        """Replace an exact block of text inside an existing file."""
        return self._crud({"op": "patch", "path": path, "search": search, "replace": replace,
                           "replace_all": replace_all}, wait)

    def patch_blocks(self, path, blocks, wait=True):
        """Apply several {"search": ..., "replace": ...} blocks atomically."""
        return self._crud({"op": "patch", "path": path, "blocks": blocks}, wait)

    def batch_write(self, files, wait=True):
        """Create/update many files in one atomic request. files = {"path": "content", ...}"""
        return self._crud({"op": "batch", "files": files}, wait)

    def delete_path(self, path, wait=True):
        return self._crud({"op": "delete", "path": path}, wait)

    def mkdir(self, path):
        return self._crud({"op": "mkdir", "path": path})

    def list_dir(self, path=".", show_all=False):
        return self._crud({"op": "list", "path": path, "show_all": show_all}).get("entries", [])

    def tree(self, path=".", depth=3, show_all=False, as_text=True):
        """.gitignore-aware tree. Returns an indented text view (or the raw structure with as_text=False)."""
        r = self._crud({"op": "tree", "path": path, "depth": depth, "show_all": show_all})
        if not as_text:
            return r
        lines = [r.get("root", ".") + "/"]

        def walk(nodes, prefix):
            for i, n in enumerate(nodes or []):
                last = i == len(nodes) - 1
                lines.append(prefix + ("`-- " if last else "|-- ") + n["name"] + ("/" if n["type"] == "dir" else ""))
                if n.get("children"):
                    walk(n["children"], prefix + ("    " if last else "|   "))

        walk(r.get("children"), "")
        if r.get("truncated"):
            lines.append("... (truncated)")
        return "\n".join(lines)

    def stat(self, path):
        return self._crud({"op": "stat", "path": path})

    # ------------------------------------------------------------------ team
    def goal(self):
        """The shared goal.md text for this project."""
        return self._request("GET", "/api/team/goal").get("goal", "")

    def say(self, body, to="all"):
        """Post a message to one teammate or to 'all'."""
        return self._request("POST", "/api/team/say", {"to": to, "body": body}).get("message", {})

    def inbox(self, since=0):
        """Messages on the project board since a unix timestamp."""
        return self._request("GET", "/api/team/inbox", params={"since": since}).get("messages", [])

    # ------------------------------------------------------------------ git
    def git_status(self):
        return self._request("GET", "/api/git/status")

    def git_snapshot(self, message="OpenPath AI checkpoint"):
        """Commit the whole workspace as a restore point the operator can roll back to."""
        return self._request("POST", "/api/git/snapshot", {"message": message}).get("result", {})


def _cli():
    import sys
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print("usage: python openpath_client.py handshake | run <cmd> | read <path> | tree [path] | ps")
        return
    op = OpenPathClient(agent="openpath-cli")
    cmd = args[0]
    if cmd == "handshake":
        print(json.dumps(op.handshake(), indent=2))
    elif cmd == "run":
        r = op.run(" ".join(args[1:]))
        sys.exit(r.get("exit_code", 0) if isinstance(r, dict) else 0)
    elif cmd == "read":
        print(op.read_file(args[1]))
    elif cmd == "tree":
        print(op.tree(args[1] if len(args) > 1 else "."))
    elif cmd == "ps":
        print(json.dumps(op.processes(), indent=2))
    else:
        print("unknown command: " + cmd)


if __name__ == "__main__":
    _cli()
