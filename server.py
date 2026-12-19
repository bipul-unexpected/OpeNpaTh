#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OpenPath — Self-Hosted Local DevOps Automation Runner & Authenticated Workspace Gateway
=======================================================================================

Single-file FastAPI backend that lets a remote AI agent (Claude, ChatGPT, Grok, Cursor,
or any custom Python agent) operate inside ONE folder on your machine — safely:

  * Workspace Path Jail (realpath-confined CRUD: read / write / patch / delete / list / tree / batch)
  * 3-way execution modes: FULL_AUTO, SMART_HYBRID, MANUAL_APPROVAL (+ smart whitelist)
  * Terminal runner with CI=true non-interactive env, timeouts and background daemons (psutil)
  * Safety Shield hard blacklist + custom blocked patterns + command path guard
  * Real Cloudflare Quick Tunnel / Named Tunnel + Ngrok tunnel manager (failover / simultaneous)
  * Git Time Machine (auto snapshot + 1-click rollback with safety refs)
  * MASTER STOP & CRUSH 5-stage emergency lockdown
  * Live connection.md generator + zero-dependency OpenPathClient SDK
  * SQLite audit log (openpath_audit.db) + JSON config (openpath_config.json)

Run:
    python server.py                      # http://127.0.0.1:8000
    python server.py --port 8000 --workspace "D:/Projects/AI_Workspace" --open

The dashboard (index.html) is only served with full control to the local machine.
Remote callers (through tunnels) can only use the Bearer-token API.
"""
from __future__ import annotations

import argparse
import base64
import contextvars
import csv
import ctypes
import difflib
import fnmatch
import glob
import hashlib
import io
import json
import locale
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_MISSING: List[str] = []
try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    _MISSING.append("psutil")
try:
    import uvicorn  # type: ignore
    from fastapi import Body, Depends, FastAPI, Request  # type: ignore
    from fastapi.exceptions import RequestValidationError  # type: ignore
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response  # type: ignore
    from starlette.concurrency import run_in_threadpool  # type: ignore
    from pydantic import BaseModel  # type: ignore
except ImportError:  # pragma: no cover
    _MISSING.append("fastapi uvicorn pydantic")
if _MISSING:  # pragma: no cover
    sys.stderr.write(
        "\n[OpenPath] Missing Python packages: %s\n" % ", ".join(_MISSING)
    )
    if getattr(sys, "frozen", False):
        sys.stderr.write(
            "           This program was built without those libraries, so a double-click cannot start it.\n"
            "           From the clone, install them into the same Python you build with, then build again:\n"
            "             py -3 -m pip install -r requirements.txt\n"
            "             py -3 packaging/build.py\n\n"
        )
        if os.name == "nt":
            try:
                input("Press Enter to close this window.")
            except EOFError:
                pass
    else:
        sys.stderr.write("           Install them with:  pip install -r requirements.txt\n\n")
    sys.exit(1)

try:  # make console output robust on Windows code pages
    sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(errors="replace")  # type: ignore[attr-defined]
except Exception:
    pass

# =============================================================================
# Constants & paths
# =============================================================================
def _bundle_dir() -> Path:
    """Folder that holds index.html. Inside a packaged app this is the unpacked bundle, not the exe."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def _data_dir() -> Path:
    """Writable folder for config, projects and the audit log. Survives rebuilding the app."""
    env = os.environ.get("OPENPATH_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        # macOS .app: .../Name.app/Contents/MacOS/Name → the folder that contains the .app
        if sys.platform == "darwin" and exe.parent.name == "MacOS" and len(exe.parents) >= 4:
            return exe.parents[3]
        return exe.parent
    return Path(__file__).resolve().parent


VERSION = "1.3.0"
AGENT_DOC_URL = "https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/docs/AI-AGENTS.md"
APP_DIR = _bundle_dir()
DATA_DIR = _data_dir()
CONFIG_PATH = DATA_DIR / "openpath_config.json"
PROJECTS_PATH = DATA_DIR / "openpath_projects.json"
AUDIT_DB_PATH = DATA_DIR / "openpath_audit.db"
INDEX_PATH = APP_DIR / "index.html"
SDK_PATH = APP_DIR / "openpath_client.py"
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
NET: Dict[str, Any] = {"host": "127.0.0.1", "port": 8000}
UI_KEY = secrets.token_urlsafe(32)  # per-process dashboard key (CSRF / cross-site protection)
SHUTDOWN = threading.Event()
STARTED_AT = time.time()
MODES = ("FULL_AUTO", "SMART_HYBRID", "MANUAL_APPROVAL")
SHELL_NAMES = ("auto", "powershell", "cmd", "bash", "sh", "wsl")
READ_OPS = {"read", "list", "tree", "stat"}
MUTATING_OPS = {"write", "patch", "delete", "batch", "mkdir"}
PERM_FOR_OP = {
    "read": "allow_read", "list": "allow_read", "tree": "allow_read", "stat": "allow_read",
    "write": "allow_write", "mkdir": "allow_write", "batch": "allow_write",
    "patch": "allow_patch", "delete": "allow_delete",
}
FINAL_TASK_STATES = {"DONE", "FAILED", "REJECTED", "EXPIRED", "PURGED", "BLOCKED"}

RUNTIME: Dict[str, Any] = {
    "crushed": False,
    "last_crush": None,
    "requests": 0,
    "blocked": 0,
    "executed": 0,
    "last_auto_snapshot": 0.0,
    "last_session_snapshot": 0.0,
    "auth_failures": {},
}
RUNTIME_LOCK = threading.RLock()
# Set for the current request/thread when a lane token is in use. Empty means the global workspace.
LANE: contextvars.ContextVar = contextvars.ContextVar("openpath_lane", default=None)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


# =============================================================================
# Small utilities
# =============================================================================
class OPError(Exception):
    """An error that is returned to the API caller as structured JSON."""

    def __init__(self, message: str, status: int = 400, code: str = "error", **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def now_iso(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).isoformat(timespec="seconds")


def mask_secret(s: str, keep: int = 4) -> str:
    if not s:
        return ""
    return "\u2022" * 8 + s[-keep:]


def clamp(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, f))


def truncate(s: str, limit: int) -> Tuple[str, bool]:
    if s is None:
        return "", False
    if len(s) <= limit:
        return s, False
    return s[:limit] + "\n\u2026[truncated by OpenPath]", True


_PREF_ENC = locale.getpreferredencoding(False) or "utf-8"


def decode_bytes(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return b.decode(_PREF_ENC, errors="replace")
        except LookupError:
            return b.decode("utf-8", errors="replace")


def secure_eq(a: str, b: str) -> bool:
    return secrets.compare_digest((a or "").encode("utf-8"), (b or "").encode("utf-8"))


def new_token() -> str:
    return "op_live_" + secrets.token_hex(20)


def is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:8192]


# =============================================================================
# Live log ring buffer (terminal stream)
# =============================================================================
_LOG: deque = deque(maxlen=8000)
_LOG_SEQ = [0]
_LOG_LOCK = threading.Lock()
_CONSOLE_STREAMS = {"system", "tunnel", "audit", "cmd"}


def log(text: Any, stream: str = "system", src: str = "openpath") -> None:
    s = strip_ansi(str(text)).replace("\r\n", "\n")
    if s.endswith("\n"):
        s = s[:-1]
    lines = s.split("\n")
    ts = time.time()
    with _LOG_LOCK:
        for ln in lines:
            if "\r" in ln:
                ln = ln.split("\r")[-1]
            _LOG_SEQ[0] += 1
            _LOG.append({"id": _LOG_SEQ[0], "ts": ts, "stream": stream, "src": src, "text": ln[:4000]})
    if stream in _CONSOLE_STREAMS:
        try:
            for ln in lines:
                print(f"[{time.strftime('%H:%M:%S')}] {src}: {ln}", flush=True)
        except Exception:
            pass


def logs_since(cursor: int, limit: int = 600) -> Tuple[List[dict], int, bool]:
    with _LOG_LOCK:
        if not _LOG:
            return [], _LOG_SEQ[0], False
        first = _LOG[0]["id"]
        items = [e for e in _LOG if e["id"] > cursor]
        reset = cursor < first - 1 or len(items) > limit
        return items[-limit:], _LOG_SEQ[0], reset


# =============================================================================
# Audit log (SQLite)
# =============================================================================
AUDIT_CATEGORIES = {
    "terminal": "type IN ('EXEC','KILL')",
    "crud": "type IN ('READ','WRITE','PATCH','DELETE','LIST','TREE','BATCH','MKDIR','STAT')",
    "blocked": "status='BLOCKED'",
    "approvals": "decision IN ('QUEUED','APPROVED','REJECTED','EXPIRED','PURGED')",
    "system": "type IN ('TUNNEL','GIT','CRUSH','CONFIG','TOKEN','AUTH','SYSTEM','HANDSHAKE','REARM')",
    "errors": "status IN ('FAILED','ERROR','TIMEOUT')",
}


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                type TEXT NOT NULL,
                target TEXT,
                decision TEXT,
                status TEXT,
                duration_ms REAL,
                exit_code INTEGER,
                origin TEXT,
                remote_addr TEXT,
                detail TEXT)"""
        )
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_events_type ON events(type)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_events_status ON events(status)")
        self._writes = 0

    def add(self, type_: str, target: str, status: str, decision: str = "AUTO", duration_ms: float = 0.0,
            exit_code: Optional[int] = None, origin: str = "system", remote_addr: str = "",
            detail: Optional[dict] = None, quiet: bool = False) -> int:
        d = json.dumps(detail or {}, default=str)
        if len(d) > 900_000:
            d = json.dumps({"truncated": True, "preview": d[:200_000]})
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO events(ts,type,target,decision,status,duration_ms,exit_code,origin,remote_addr,detail) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (time.time(), type_, (target or "")[:2000], decision, status, round(float(duration_ms or 0), 2),
                 exit_code, origin, remote_addr, d),
            )
            rid = int(cur.lastrowid or 0)
            self._writes += 1
            if self._writes % 500 == 0:
                self.conn.execute("DELETE FROM events WHERE id < (SELECT MAX(id) - 50000 FROM events)")
        if not quiet:
            log(f"[{type_}] {status} \u00b7 {decision} \u00b7 {(target or '')[:160]}", "audit", origin or "audit")
        return rid

    @staticmethod
    def _row(r: tuple) -> dict:
        try:
            detail = json.loads(r[10] or "{}")
        except ValueError:
            detail = {"raw": r[10]}
        return {"id": r[0], "ts": r[1], "time": now_iso(r[1]), "type": r[2], "target": r[3], "decision": r[4],
                "status": r[5], "duration_ms": r[6], "exit_code": r[7], "origin": r[8], "remote_addr": r[9],
                "detail": detail}

    def _where(self, q: str, category: str) -> Tuple[str, list]:
        clauses, params = [], []
        if category and category in AUDIT_CATEGORIES:
            clauses.append(AUDIT_CATEGORIES[category])
        q = (q or "").strip()
        if q:
            like = f"%{q}%"
            clauses.append("(target LIKE ? OR type LIKE ? OR status LIKE ? OR origin LIKE ? OR detail LIKE ? "
                           "OR CAST(exit_code AS TEXT) = ?)")
            params += [like, like, like, like, like, q]
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    def query(self, q: str = "", category: str = "all", limit: int = 200, offset: int = 0) -> List[dict]:
        where, params = self._where(q, category)
        with self.lock:
            rows = self.conn.execute(
                f"SELECT * FROM events {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                params + [int(limit), int(offset)],
            ).fetchall()
        return [self._row(r) for r in rows]

    def get(self, rid: int) -> Optional[dict]:
        with self.lock:
            r = self.conn.execute("SELECT * FROM events WHERE id=?", (rid,)).fetchone()
        return self._row(r) if r else None

    def counts(self) -> dict:
        with self.lock:
            c = self.conn.cursor()
            total = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            out = {"total": total}
            for k, cond in AUDIT_CATEGORIES.items():
                out[k] = c.execute(f"SELECT COUNT(*) FROM events WHERE {cond}").fetchone()[0]
            out["ok"] = c.execute("SELECT COUNT(*) FROM events WHERE status IN ('OK','STARTED')").fetchone()[0]
            durs = [r[0] for r in c.execute(
                "SELECT duration_ms FROM (SELECT duration_ms FROM events WHERE duration_ms > 0 "
                "ORDER BY id DESC LIMIT 500)").fetchall()]
        durs.sort()
        out["p99_ms"] = round(durs[min(len(durs) - 1, int(len(durs) * 0.99))], 1) if durs else 0
        out["p50_ms"] = round(durs[len(durs) // 2], 1) if durs else 0
        return out

    def clear(self) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM events")


AUDIT: Optional[AuditLog] = None


def audit(type_: str, target: str, status: str, **kw: Any) -> int:
    if AUDIT is None:
        return 0
    try:
        return AUDIT.add(type_, target, status, **kw)
    except Exception as e:  # never let auditing break a request
        log(f"audit write failed: {e}", "stderr")
        return 0


# =============================================================================
# Configuration (openpath_config.json)
# =============================================================================
def default_config() -> Dict[str, Any]:
    return {
        "workspace": str(Path.home() / "OpenPath_Workspace"),
        "workspace_locked": False,
        "mode": "FULL_AUTO",
        "preset": "custom",
        "permissions": {
            "allow_read": True, "allow_write": True, "allow_patch": True,
            "allow_delete": True, "allow_exec": True,
        },
        "shell": "auto",
        "timeout": 120,
        "max_read_bytes": 2 * 1024 * 1024,
        "max_output_bytes": 1024 * 1024,
        "inject_ci_env": True,
        "strict_path_guard": True,
        "access": "folder",
        "approval_timeout": 3600,
        "whitelist": [
            "ls", "dir", "pwd", "git status", "git diff", "git log", "git branch",
            "node -v", "node --version", "npm -v", "npm --version",
            "python --version", "python3 --version", "pip --version", "echo",
        ],
        "custom_blacklist": [],
        "protected_patterns": [".env.production", "id_rsa", "*.pem", ".git/config", "secrets.yaml"],
        "excluded_dirs": [".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".cache"],
        "git_auto_snapshot": "session",
        "git_max_snapshots": 50,
        "heartbeat": True,
        "tunnel": {
            "cloudflared_path": "",
            "ngrok_path": "",
            "ngrok_authtoken": "",
            "ngrok_region": "auto",
            "cf_mode": "quick",
            "cf_tunnel_token": "",
            "cf_named_url": "",
            "custom_url": "",
            "run_simultaneous": True,
            "auto_reconnect": True,
            "autostart": "none",
        },
        "provider": {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "",
            "concurrency": 4,
            "step_budget": 20,
        },
        "token": "",
        "token_created": 0,
    }


CONFIG: Dict[str, Any] = {}
CONFIG_LOCK = threading.RLock()


def _deep_merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def save_config() -> None:
    with CONFIG_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(CONFIG, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
        if not IS_WIN:
            try:
                os.chmod(CONFIG_PATH, 0o600)
            except OSError:
                pass


def load_config() -> None:
    cfg = default_config()
    if CONFIG_PATH.exists():
        try:
            _deep_merge(cfg, json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (ValueError, OSError) as e:
            bak = CONFIG_PATH.with_suffix(".json.corrupt")
            try:
                shutil.copy2(CONFIG_PATH, bak)
            except OSError:
                pass
            log(f"Config file was unreadable ({e}); a backup was saved to {bak.name} and defaults loaded.", "stderr")
    if cfg.get("mode") not in MODES:
        cfg["mode"] = "SMART_HYBRID"
    if cfg.get("access") not in ("folder", "full"):
        cfg["access"] = "folder"
    if not cfg.get("token"):
        cfg["token"] = new_token()
        cfg["token_created"] = time.time()
    with CONFIG_LOCK:
        CONFIG.clear()
        CONFIG.update(cfg)
    save_config()


def public_config() -> Dict[str, Any]:
    with CONFIG_LOCK:
        c = json.loads(json.dumps(CONFIG))
    t = c.get("tunnel", {})
    t["has_ngrok_authtoken"] = bool(t.get("ngrok_authtoken"))
    t["ngrok_authtoken"] = mask_secret(t.get("ngrok_authtoken", ""))
    t["has_cf_tunnel_token"] = bool(t.get("cf_tunnel_token"))
    t["cf_tunnel_token"] = mask_secret(t.get("cf_tunnel_token", ""))
    prov = c.setdefault("provider", {})
    prov["has_api_key"] = bool(prov.get("api_key"))
    prov["api_key"] = mask_secret(prov.get("api_key", ""))
    c.pop("token", None)
    return c


# =============================================================================
# Workspace Path Jail
# =============================================================================
def _danger_dirs() -> List[str]:
    if IS_WIN:
        sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
        return [sysdrive, os.environ.get("SystemRoot", r"C:\Windows"),
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                os.environ.get("ProgramData", r"C:\ProgramData")]
    return ["/", "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/sbin", "/sys", "/usr",
            "/var", "/opt", "/System", "/Library", "/Applications", "/private", "/Users", "/home"]


def _nc(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def within(root: str, target: str) -> bool:
    r = _nc(root)
    t = os.path.normcase(target)
    try:
        return os.path.commonpath([r, t]) == r
    except ValueError:  # different drives on Windows
        return False


def global_root() -> str:
    """The operator's selected workspace, ignoring any agent lane."""
    return os.path.realpath(os.path.expandvars(os.path.expanduser(CONFIG.get("workspace") or "")))


def ws_root() -> str:
    lane = LANE.get()
    if lane and lane.get("root"):
        return os.path.realpath(lane["root"])
    return global_root()


def validate_workspace(path_str: str) -> Dict[str, Any]:
    raw = (path_str or "").strip().strip('"').strip("'")
    info: Dict[str, Any] = {"input": raw, "path": "", "exists": False, "is_dir": False, "writable": False,
                            "is_git": False, "entries": 0, "warnings": [], "error": "", "ok": False,
                            "can_create": False}
    if not raw:
        info["error"] = "Enter a folder path."
        return info
    p = os.path.expandvars(os.path.expanduser(raw))
    if not os.path.isabs(p):
        info["error"] = "Use a full (absolute) path, e.g. D:\\Projects\\AI_Workspace or /home/me/projects/app."
        return info
    real = os.path.realpath(p)
    info["path"] = real
    info["exists"] = os.path.exists(real)
    info["is_dir"] = os.path.isdir(real)
    ncr = os.path.normcase(real)
    if Path(real).parent == Path(real) or ncr in {os.path.normcase(os.path.realpath(d)) for d in _danger_dirs()}:
        info["error"] = "Refusing to use a drive root or system folder as the workspace jail. Pick a project folder."
        return info
    if ncr == os.path.normcase(os.path.realpath(str(Path.home()))):
        info["warnings"].append("This is your entire home folder. The AI could reach all of your personal files. "
                                "A dedicated project folder is strongly recommended.")
    if within(real, str(APP_DIR)) or within(real, str(DATA_DIR)):
        info["warnings"].append("This folder contains OpenPath itself. OpenPath's own files stay protected, "
                                "but a separate project folder is cleaner.")
    if info["exists"] and not info["is_dir"]:
        info["error"] = "That path is a file, not a folder."
        return info
    if not info["exists"]:
        info["can_create"] = os.path.isdir(os.path.dirname(real)) or True
        info["error"] = "Folder does not exist yet. It will be created when you apply."
        return info
    info["writable"] = os.access(real, os.W_OK)
    info["is_git"] = os.path.isdir(os.path.join(real, ".git"))
    try:
        n = 0
        with os.scandir(real) as it:
            for _ in it:
                n += 1
                if n >= 1000:
                    break
        info["entries"] = n
    except OSError as e:
        info["error"] = f"Cannot read folder: {e}"
        return info
    if not info["writable"]:
        info["warnings"].append("Folder is not writable by OpenPath; writes will fail.")
    info["ok"] = True
    return info


def _internal_files() -> set:
    files = {CONFIG_PATH, PROJECTS_PATH, AUDIT_DB_PATH, INDEX_PATH, SDK_PATH, APP_DIR / "server.py",
             Path(str(AUDIT_DB_PATH) + "-wal"), Path(str(AUDIT_DB_PATH) + "-shm"),
             CONFIG_PATH.with_suffix(".json.tmp"), PROJECTS_PATH.with_suffix(".json.tmp")}
    return {os.path.normcase(os.path.realpath(str(f))) for f in files}


def _is_danger_exact(real: str) -> bool:
    try:
        if Path(real).parent == Path(real):
            return True
    except OSError:
        return True
    ncr = os.path.normcase(real)
    for d in _danger_dirs():
        try:
            if d and ncr == os.path.normcase(os.path.realpath(d)):
                return True
        except OSError:
            continue
    return False


def _resolve_open(rel: str) -> Tuple[str, str]:
    """Full access. Relative paths start in the agent folder. Absolute paths may be anywhere this process can reach."""
    root = ws_root()
    rel = (rel if rel is not None else ".").strip() or "."
    if "\x00" in rel:
        raise OPError("Invalid path (NUL byte).", 400, "bad_path")
    abs_like = os.path.isabs(rel) or (IS_WIN and re.match(r"^[a-zA-Z]:", rel) is not None) or rel.startswith("\\\\")
    if abs_like:
        candidate = os.path.expandvars(os.path.expanduser(rel))
    else:
        if not root or not os.path.isdir(root):
            raise OPError("The workspace folder does not exist. Set it in OpenPath (Workspace popup).", 409, "no_workspace")
        candidate = os.path.join(root, rel)
    real = os.path.realpath(candidate)
    if _is_danger_exact(real):
        raise OPError("That path is a drive root or a system folder. Pick a folder inside it.", 403, "jail", resolved=real)
    return real, real.replace(os.sep, "/")


def resolve_in_jail(rel: str) -> Tuple[str, str]:
    """Resolve a user/AI supplied path. Folder access stays inside the workspace. Full access uses _resolve_open."""
    if CONFIG.get("access") == "full":
        return _resolve_open(rel)
    root = ws_root()
    if not root or not os.path.isdir(root):
        raise OPError("The workspace folder does not exist. Set it in OpenPath (Workspace popup).", 409, "no_workspace")
    rel = (rel if rel is not None else ".").strip() or "."
    if "\x00" in rel:
        raise OPError("Invalid path (NUL byte).", 400, "bad_path")
    if os.path.isabs(rel) or (IS_WIN and re.match(r"^[a-zA-Z]:", rel)) or rel.startswith("\\\\"):
        candidate = rel
    else:
        candidate = os.path.join(root, rel)
    real = os.path.realpath(candidate)
    if not within(root, real):
        raise OPError(f"Path '{rel}' resolves outside the workspace jail.", 403, "jail", resolved=real)
    relp = os.path.relpath(real, root).replace(os.sep, "/")
    return real, ("." if relp in ("", ".") else relp)


def is_protected(rel: str) -> Optional[str]:
    low = rel.replace("\\", "/").lower().strip("/")
    base = low.rsplit("/", 1)[-1]
    for pat in CONFIG.get("protected_patterns", []):
        pl = (pat or "").strip().replace("\\", "/").lower().strip("/")
        if not pl:
            continue
        if "/" in pl:
            if fnmatch.fnmatch(low, pl) or fnmatch.fnmatch(low, "*/" + pl):
                return pat
        elif fnmatch.fnmatch(base, pl):
            return pat
    return None


def guard_path(abs_path: str, rel: str, mutating: bool) -> None:
    if os.path.normcase(abs_path) in _internal_files():
        raise OPError("OpenPath's own files (config, token, audit DB, server) are protected.", 403, "protected")
    pat = is_protected(rel)
    if pat:
        raise OPError(f"'{rel}' matches protected file pattern '{pat}' (masked for AI access).", 403, "protected")
    if mutating:
        parts = [p for p in rel.replace("\\", "/").lower().split("/") if p not in ("", ".")]
        if ".git" in parts:
            raise OPError("The .git directory is protected from direct AI modification.", 403, "protected")


# =============================================================================
# Safety Shield: hard blacklist, custom patterns, command path guard
# =============================================================================
_CS = r"(?:^|[;&|(`{]\s*|\b(?:sudo|doas|exec|nohup|call|start|time)\s+)"
HARD_BLACKLIST: List[Tuple[str, str]] = [
    ("rm -rf /", r"\brm\s+(?:-{1,2}[\w-]+\s+)*['\"]?(?:/|/\*|~|~/|~/\*|\$home/?|\$\{home\}/?)['\"]?(?=\s|$|;|&|\|)"),
    ("--no-preserve-root", r"--no-preserve-root"),
    ("mkfs", _CS + r"mkfs(?:\.\w+)?\b"),
    ("format <drive>", _CS + r"format(?:\.com)?\s+[a-z]:"),
    ("Format-Volume", r"\bformat-volume\b"),
    ("shutdown", _CS + r"shutdown(?:\.exe)?\b"),
    ("reboot", _CS + r"reboot\b"),
    ("halt / poweroff", _CS + r"(?:halt|poweroff)\b"),
    ("init 0 / init 6", _CS + r"init\s+[06]\b"),
    ("Stop-/Restart-Computer", r"\b(?:stop|restart)-computer\b"),
    ("reg delete", _CS + r"reg(?:\.exe)?\s+delete\b"),
    ("diskpart", _CS + r"diskpart(?:\.exe)?\b"),
    ("bcdedit", _CS + r"bcdedit(?:\.exe)?\b"),
    ("vssadmin delete shadows", r"\bvssadmin\b.*\bdelete\b"),
    ("cipher /w", r"\bcipher(?:\.exe)?\s+/w"),
    ("del /f /s /q C:\\", r"\b(?:del|erase|rd|rmdir|remove-item|ri)\b[^\n;&|]*?\s['\"]?[a-z]:[\\/]?\*?['\"]?(?=\s|$|;|&|\|)"),
    ("dd to raw disk", r"\bdd\b[^\n]*\bof=/dev/(?:sd|hd|nvme|disk|mmcblk|xvd|vd)"),
    ("write to raw disk", r">\s*/dev/(?:sd|hd|nvme|disk|mmcblk|xvd|vd)\w*"),
    ("fork bomb", r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    ("chmod/chown -R /", r"\bch(?:mod|own)\s+(?:-\w+\s+)*-\w*r\w*\s+(?:\S+\s+)?/(?=\s|$)"),
]
_HARD_RE = [(label, re.compile(rx, re.IGNORECASE)) for label, rx in HARD_BLACKLIST]


def blacklist_hit(cmd: str) -> Optional[str]:
    norm = " ".join(cmd.lower().split())
    for label, rx in _HARD_RE:
        if rx.search(norm):
            return f"hard blacklist: {label}"
    for pat in CONFIG.get("custom_blacklist", []):
        p = " ".join((pat or "").lower().split())
        if p and p in norm:
            return f"custom blocked pattern: {pat}"
    return None


_POSIX_SAFE_ABS = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin", "/dev/tty", "/dev/zero",
                   "/dev/urandom", "/dev/random")
_POSIX_EXEC_PREFIX = ("/usr/bin/", "/bin/", "/usr/local/bin/", "/opt/homebrew/bin/")
_ENV_ESCAPE_RE = re.compile(
    r"^(\$\{?home\}?|\$env:|%userprofile%|%systemroot%|%windir%|%programfiles|%appdata%|%localappdata%|"
    r"%homepath%|%homedrive%|%systemdrive%|%public%|%temp%|%tmp%)", re.IGNORECASE)


def path_guard(cmd: str, cwd_abs: str) -> Optional[str]:
    """Best-effort detection of shell commands that reference paths outside the jail."""
    if CONFIG.get("access") == "full":
        return None
    root = ws_root()
    try:
        toks = shlex.split(cmd, posix=not IS_WIN)
    except ValueError:
        toks = cmd.split()
    cands: List[str] = []
    for t in toks:
        t = t.strip().strip('"').strip("'")
        if not t:
            continue
        for piece in re.split(r"(?:&&|\|\||[;|&<>()])", t):
            piece = piece.strip().strip('"').strip("'")
            if not piece:
                continue
            cands.append(piece)
            if "=" in piece:
                cands.append(piece.split("=", 1)[1].strip('"').strip("'"))
    for c in cands:
        if not c or "://" in c:
            continue
        if _ENV_ESCAPE_RE.match(c):
            return f"references a location outside the workspace: {c}"
        is_abs = False
        target = c
        if IS_WIN:
            if re.match(r"^[a-zA-Z]:([\\/]|$)", c) or c.startswith("\\\\"):
                is_abs = True
                if re.match(r"^[a-zA-Z]:$", c):
                    target = c + "\\"
            elif c in ("/", "\\") or re.match(r"^\\[^\\]", c) or re.match(r"^/[^/\s]+/", c):
                is_abs = True
                target = os.path.splitdrive(cwd_abs)[0] + c.replace("/", "\\")
        else:
            if c.startswith("/"):
                if c in _POSIX_SAFE_ABS or c.startswith(_POSIX_EXEC_PREFIX):
                    continue
                is_abs = True
            elif c == "~" or c.startswith("~/") or re.match(r"^~\w", c):
                is_abs = True
                target = os.path.expanduser(c)
        has_dotdot = re.search(r"(^|[\\/])\.\.([\\/]|$)", c) is not None
        if not is_abs and not has_dotdot:
            continue
        resolved = os.path.realpath(target if os.path.isabs(target) else os.path.join(cwd_abs, target))
        if not within(root, resolved):
            return f"path '{c}' resolves outside the workspace jail ({resolved})"
    return None


def is_whitelisted(cmd: str) -> bool:
    c = " ".join(cmd.strip().split())
    if re.search(r"[;&|<>`\n\r(){}]|\$\(", c):
        return False
    cl = c.lower()
    for w in CONFIG.get("whitelist", []):
        wl = " ".join((w or "").strip().split()).lower()
        if wl and (cl == wl or cl.startswith(wl + " ")):
            return True
    return False


def needs_approval(kind: str, op: str, cmd: str = "") -> bool:
    mode = CONFIG.get("mode", "SMART_HYBRID")
    if mode == "FULL_AUTO":
        return False
    if kind == "crud" and op in READ_OPS:
        return False
    if mode == "MANUAL_APPROVAL":
        return True
    # SMART_HYBRID
    if kind == "crud":
        return op == "delete"
    return not is_whitelisted(cmd)


# =============================================================================
# Shells & process execution
# =============================================================================
_SHELL_CACHE: Dict[str, Any] = {}


def _git_bash_path() -> Optional[str]:
    bases = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs") if os.environ.get("LOCALAPPDATA") else None]
    for b in bases:
        if b:
            p = Path(b) / "Git" / "bin" / "bash.exe"
            if p.exists():
                return str(p)
    w = shutil.which("bash")
    if w and "system32" not in w.lower():
        return w
    return None


def detect_shells(force: bool = False) -> Dict[str, Dict[str, Any]]:
    if _SHELL_CACHE and not force:
        return _SHELL_CACHE
    out: Dict[str, Dict[str, Any]] = {}
    pwsh = shutil.which("pwsh")
    ps = pwsh or (shutil.which("powershell") if IS_WIN else None)
    out["powershell"] = {"available": bool(ps), "path": ps,
                         "label": "PowerShell 7 (pwsh)" if pwsh else ("Windows PowerShell" if ps else "PowerShell")}
    if IS_WIN:
        out["cmd"] = {"available": True, "path": os.environ.get("COMSPEC", "cmd.exe"), "label": "Windows CMD"}
        gb = _git_bash_path()
        out["bash"] = {"available": bool(gb), "path": gb, "label": "Git Bash"}
        sh = str(Path(gb).with_name("sh.exe")) if gb and Path(gb).with_name("sh.exe").exists() else None
        out["sh"] = {"available": bool(sh), "path": sh, "label": "sh (Git)"}
        wsl = shutil.which("wsl")
        out["wsl"] = {"available": bool(wsl), "path": wsl, "label": "WSL (bash)"}
    else:
        b = shutil.which("bash")
        s = shutil.which("sh")
        out["cmd"] = {"available": False, "path": None, "label": "Windows CMD"}
        out["bash"] = {"available": bool(b), "path": b, "label": "bash"}
        out["sh"] = {"available": bool(s), "path": s, "label": "sh"}
        out["wsl"] = {"available": False, "path": None, "label": "WSL"}
    _SHELL_CACHE.clear()
    _SHELL_CACHE.update(out)
    return out


def resolve_shell(name: Optional[str]) -> Tuple[str, str]:
    shells = detect_shells()
    name = (name or "auto").lower()
    if name not in SHELL_NAMES:
        raise OPError(f"Unknown shell '{name}'. Use one of: {', '.join(SHELL_NAMES)}", 400, "shell")
    order = (["powershell", "cmd"] if IS_WIN else ["bash", "sh"]) if name == "auto" else [name]
    for n in order:
        s = shells.get(n) or {}
        if s.get("available") and s.get("path"):
            return n, s["path"]
    raise OPError(f"Shell '{name}' is not available on this machine.", 400, "shell")


def build_command(shell_name: str, shell_path: str, cmd: str) -> Any:
    if shell_name == "powershell":
        script = ("$ProgressPreference='SilentlyContinue'; "
                  "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}\n"
                  + cmd + "\n$__opok=$?; if ($LASTEXITCODE) { exit $LASTEXITCODE }; if (-not $__opok) { exit 1 }")
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        args = [shell_path, "-NoLogo", "-NoProfile", "-NonInteractive"]
        if IS_WIN:
            args += ["-ExecutionPolicy", "Bypass"]
        return args + ["-EncodedCommand", enc]
    if shell_name == "cmd":
        return f'"{shell_path}" /d /s /c "{cmd}"'
    if shell_name == "wsl":
        return [shell_path, "-e", "bash", "-c", cmd]
    return [shell_path, "-c", cmd]


def build_env() -> Dict[str, str]:
    env = os.environ.copy()
    if CONFIG.get("inject_ci_env", True):
        env.update({
            "CI": "true", "NO_COLOR": "1", "NON_INTERACTIVE": "1", "FORCE_COLOR": "0", "TERM": "dumb",
            "DEBIAN_FRONTEND": "noninteractive", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "PAGER": "cat",
            "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "NPM_CONFIG_YES": "true",
            "npm_config_yes": "true", "NPM_CONFIG_FUND": "false", "NPM_CONFIG_AUDIT": "false",
            "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "HOMEBREW_NO_AUTO_UPDATE": "1",
            "NEXT_TELEMETRY_DISABLED": "1",
        })
    env["OPENPATH"] = "1"
    env["OPENPATH_WORKSPACE"] = ws_root()
    return env


def spawn(argv: Any, cwd: Optional[str], env: Optional[Dict[str, str]], merge_stderr: bool = False) -> subprocess.Popen:
    kw: Dict[str, Any] = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE, bufsize=0)
    if IS_WIN:
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | 0x08000000  # NO_WINDOW
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(argv, **kw)


def kill_tree(pid: int, wait: bool = True) -> List[dict]:
    killed: List[dict] = []
    try:
        parent = psutil.Process(pid)
    except psutil.Error:
        return killed
    try:
        children = parent.children(recursive=True)
    except psutil.Error:
        children = []
    procs = children + [parent]
    for p in procs:
        try:
            info = {"pid": p.pid, "name": p.name(), "rss": p.memory_info().rss}
        except psutil.Error:
            info = {"pid": p.pid, "name": "?", "rss": 0}
        try:
            p.kill()
            killed.append(info)
        except psutil.NoSuchProcess:
            pass
        except psutil.Error as e:
            info["error"] = str(e)
            killed.append(info)
    if not IS_WIN:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if wait:
        try:
            psutil.wait_procs(procs, timeout=3)
        except psutil.Error:
            pass
    return killed


def _listen_ports(p: "psutil.Process") -> List[int]:
    fn = getattr(p, "net_connections", None) or getattr(p, "connections", None)
    if not fn:
        return []
    try:
        return [c.laddr.port for c in fn(kind="inet") if c.status == psutil.CONN_LISTEN and c.laddr]
    except (psutil.Error, OSError):
        return []


class ManagedProc:
    def __init__(self, popen: subprocess.Popen, cmd: str, cwd_rel: str, shell: str, origin: dict,
                 background: bool) -> None:
        self.popen = popen
        self.pid = popen.pid
        self.cmd = cmd
        self.cwd = cwd_rel
        self.shell = shell
        self.origin = origin
        self.background = background
        self.started = time.time()
        self.ended: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.status = "running"
        self.tail: deque = deque(maxlen=2000)
        self.child_cache: Dict[int, "psutil.Process"] = {}
        try:
            self.ps: Optional[psutil.Process] = psutil.Process(self.pid)
            self.ps.cpu_percent(None)
        except psutil.Error:
            self.ps = None

    def alive(self) -> bool:
        return self.popen.poll() is None and self.status == "running"

    def stats(self) -> Dict[str, Any]:
        cpu = 0.0
        mem = 0
        ports: List[int] = []
        children = 0
        if self.alive() and self.ps:
            procs = [self.ps]
            try:
                kids = self.ps.children(recursive=True)
                children = len(kids)
                for k in kids:
                    cached = self.child_cache.get(k.pid)
                    if cached is None:
                        try:
                            k.cpu_percent(None)
                        except psutil.Error:
                            pass
                        self.child_cache[k.pid] = k
                        cached = k
                    procs.append(cached)
            except psutil.Error:
                pass
            for pr in procs:
                try:
                    cpu += pr.cpu_percent(None)
                    mem += pr.memory_info().rss
                    ports += _listen_ports(pr)
                except psutil.Error:
                    pass
        return {
            "pid": self.pid, "cmd": self.cmd, "cwd": self.cwd, "shell": self.shell,
            "background": self.background, "status": self.status, "alive": self.alive(),
            "exit_code": self.exit_code, "started": self.started, "ended": self.ended,
            "uptime": round((self.ended or time.time()) - self.started, 1),
            "cpu": round(cpu, 1), "mem_mb": round(mem / 1048576, 1), "ports": sorted(set(ports)),
            "children": children, "agent": self.origin.get("agent"), "lines": len(self.tail),
        }


PROCS: Dict[int, ManagedProc] = {}
SYNC_PROCS: Dict[int, ManagedProc] = {}
PROC_LOCK = threading.RLock()


def _pump(stream: Any, mp: ManagedProc, name: str, sink: Optional[List[str]], cap: int) -> None:
    total = 0
    truncated = False
    try:
        for raw in iter(stream.readline, b""):
            line = strip_ansi(decode_bytes(raw)).rstrip("\r\n")
            if "\r" in line:
                line = line.split("\r")[-1]
            mp.tail.append((name, line))
            log(line, name, f"pid {mp.pid}")
            if sink is not None:
                if total < cap:
                    sink.append(line)
                    total += len(line) + 1
                elif not truncated:
                    sink.append("\u2026[output truncated by OpenPath]")
                    truncated = True
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def origin_label(origin: dict) -> str:
    return origin.get("agent") or ("Operator" if origin.get("role") == "ui" else "AI")


def run_sync(cmd: str, cwd_abs: str, cwd_rel: str, timeout: float, shell_name: Optional[str],
             origin: dict) -> Dict[str, Any]:
    sname, spath = resolve_shell(shell_name)
    argv = build_command(sname, spath, cmd)
    cap = int(CONFIG.get("max_output_bytes", 1024 * 1024))
    log(f"$ {cmd}", "cmd", f"{origin_label(origin)} \u00b7 {sname} \u00b7 ./{'' if cwd_rel == '.' else cwd_rel}")
    t0 = time.time()
    try:
        p = spawn(argv, cwd_abs, build_env())
    except OSError as e:
        raise OPError(f"Failed to start shell '{sname}': {e}", 500, "spawn")
    mp = ManagedProc(p, cmd, cwd_rel, sname, origin, False)
    with PROC_LOCK:
        SYNC_PROCS[p.pid] = mp
    out: List[str] = []
    err: List[str] = []
    th = [threading.Thread(target=_pump, args=(p.stdout, mp, "stdout", out, cap), daemon=True),
          threading.Thread(target=_pump, args=(p.stderr, mp, "stderr", err, cap), daemon=True)]
    for t in th:
        t.start()
    timed_out = False
    try:
        code = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(p.pid)
        try:
            code = p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = -9
        log(f"[timeout] command killed after {timeout:.0f}s", "stderr", f"pid {p.pid}")
    for t in th:
        t.join(timeout=5)
    with PROC_LOCK:
        SYNC_PROCS.pop(p.pid, None)
    killed = mp.status == "killed"
    mp.status = "exited"
    dur = (time.time() - t0) * 1000
    log(f"[exit {code}] {dur:.0f} ms{' (timed out)' if timed_out else ''}{' (killed)' if killed else ''}",
        "exit", f"pid {p.pid}")
    with RUNTIME_LOCK:
        RUNTIME["executed"] += 1
    return {"cmd": cmd, "cwd": cwd_rel, "shell": sname, "exit_code": code, "stdout": "\n".join(out),
            "stderr": "\n".join(err), "duration_ms": round(dur, 1), "timed_out": timed_out,
            "killed": killed, "pid": p.pid}


def start_background(cmd: str, cwd_abs: str, cwd_rel: str, shell_name: Optional[str],
                     origin: dict) -> Dict[str, Any]:
    with PROC_LOCK:
        alive = [m for m in PROCS.values() if m.alive()]
    if len(alive) >= 25:
        raise OPError("Too many background processes (25). Kill some first.", 429, "too_many")
    sname, spath = resolve_shell(shell_name)
    argv = build_command(sname, spath, cmd)
    log(f"$ {cmd}   [background]", "cmd", f"{origin_label(origin)} \u00b7 {sname}")
    try:
        p = spawn(argv, cwd_abs, build_env())
    except OSError as e:
        raise OPError(f"Failed to start shell '{sname}': {e}", 500, "spawn")
    mp = ManagedProc(p, cmd, cwd_rel, sname, origin, True)
    with PROC_LOCK:
        PROCS[p.pid] = mp
    threading.Thread(target=_pump, args=(p.stdout, mp, "stdout", None, 0), daemon=True).start()
    threading.Thread(target=_pump, args=(p.stderr, mp, "stderr", None, 0), daemon=True).start()

    def _waiter() -> None:
        code = p.wait()
        mp.exit_code = code
        mp.ended = time.time()
        if mp.status == "running":
            mp.status = "exited"
        log(f"[daemon {p.pid} {mp.status} \u00b7 exit code {code}] {cmd}", "exit", f"pid {p.pid}")

    threading.Thread(target=_waiter, daemon=True).start()
    with RUNTIME_LOCK:
        RUNTIME["executed"] += 1
    return {"pid": p.pid, "cmd": cmd, "cwd": cwd_rel, "shell": sname, "background": True,
            "started": mp.started, "status": "running"}


def kill_managed(pid: int, reason: str = "manual") -> Dict[str, Any]:
    with PROC_LOCK:
        mp = PROCS.get(pid) or SYNC_PROCS.get(pid)
    if not mp:
        raise OPError(f"PID {pid} is not a process started by OpenPath.", 404, "not_managed")
    if not mp.alive():
        return {"pid": pid, "killed": [], "status": mp.status, "note": "process already exited"}
    killed = kill_tree(pid)
    mp.status = "killed"
    mp.ended = time.time()
    log(f"[kill] PID {pid} tree terminated ({len(killed)} process(es)) \u2014 {reason}", "system")
    return {"pid": pid, "killed": killed, "status": "killed"}


def process_list() -> List[dict]:
    now = time.time()
    with PROC_LOCK:
        for pid in [p for p, m in PROCS.items() if m.ended and now - m.ended > 900]:
            PROCS.pop(pid, None)
        items = list(PROCS.values())
        sync_items = list(SYNC_PROCS.values())
    out = [m.stats() for m in sorted(items, key=lambda m: -m.started)]
    for m in sync_items:
        s = m.stats()
        s["foreground"] = True
        out.insert(0, s)
    return out


# =============================================================================
# Git Time Machine
# =============================================================================
GIT_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None, "root": ""}
GIT_LOCK = threading.RLock()
SNAPSHOT_PREFIX = "OpenPath"
_HASH_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
DEFAULT_GITIGNORE = ("# Added by OpenPath Git Time Machine\nnode_modules/\n.venv/\nvenv/\n__pycache__/\n"
                     "*.pyc\ndist/\nbuild/\n.next/\n.cache/\n.DS_Store\nThumbs.db\n")


def git_bin() -> Optional[str]:
    return shutil.which("git")


def git(args: List[str], timeout: float = 60, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    gb = git_bin()
    if not gb:
        raise OPError("Git is not installed or not on PATH. Install it from https://git-scm.com/downloads",
                      501, "no_git")
    env = os.environ.copy()
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "LC_ALL": env.get("LC_ALL", "C.UTF-8")
                if not IS_WIN else env.get("LC_ALL", "")})
    if IS_WIN:
        env.pop("LC_ALL", None)
    kw: Dict[str, Any] = {}
    if IS_WIN:
        kw["creationflags"] = 0x08000000
    try:
        return subprocess.run([gb, "-c", "core.quotepath=off", *args], cwd=cwd or ws_root(), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, **kw)
    except subprocess.TimeoutExpired:
        raise OPError(f"git {' '.join(args[:2])} timed out after {timeout}s", 504, "git_timeout")


def _gout(cp: subprocess.CompletedProcess) -> str:
    return decode_bytes(cp.stdout or b"").strip()


def _gerr(cp: subprocess.CompletedProcess) -> str:
    return (decode_bytes(cp.stderr or b"") or decode_bytes(cp.stdout or b"")).strip()


def git_is_repo(root: Optional[str] = None) -> bool:
    return os.path.isdir(os.path.join(root or ws_root(), ".git"))


_IDENT = ["-c", "user.name=OpenPath", "-c", "user.email=openpath@localhost", "-c", "commit.gpgsign=false"]


def git_status(force: bool = False) -> Dict[str, Any]:
    root = ws_root()
    with GIT_LOCK:
        if (not force and GIT_CACHE["data"] is not None and GIT_CACHE["root"] == root
                and time.time() - GIT_CACHE["ts"] < 4):
            return GIT_CACHE["data"]
    data: Dict[str, Any] = {"available": bool(git_bin()), "is_repo": False, "branch": "", "head": "",
                            "head_short": "", "dirty": [], "dirty_count": 0, "commits": [], "snapshots": [],
                            "last_snapshot": None, "safety_refs": [], "error": ""}
    if data["available"] and os.path.isdir(root):
        data["is_repo"] = git_is_repo(root)
        if data["is_repo"]:
            try:
                b = git(["rev-parse", "--abbrev-ref", "HEAD"], 10)
                data["branch"] = _gout(b) if b.returncode == 0 else "(no commits)"
                h = git(["rev-parse", "HEAD"], 10)
                if h.returncode == 0:
                    data["head"] = _gout(h)
                    data["head_short"] = data["head"][:7]
                st = git(["status", "--porcelain=v1"], 30)
                for line in decode_bytes(st.stdout or b"").splitlines()[:800]:  # no strip: leading space is significant
                    if len(line) > 3:
                        path = line[3:]
                        if " -> " in path:
                            path = path.split(" -> ", 1)[1]
                        data["dirty"].append({"status": line[:2].strip() or "?", "path": path.strip('"')})
                data["dirty_count"] = len(data["dirty"])
                n = int(CONFIG.get("git_max_snapshots", 50))
                lg = git(["log", f"-n{n}", "--pretty=format:%H%x1f%h%x1f%s%x1f%ct%x1f%an"], 20)
                if lg.returncode == 0:
                    for ln in _gout(lg).splitlines():
                        parts = ln.split("\x1f")
                        if len(parts) >= 5:
                            c = {"hash": parts[0], "short": parts[1], "subject": parts[2],
                                 "ts": int(parts[3] or 0), "author": parts[4],
                                 "is_snapshot": parts[2].startswith(SNAPSHOT_PREFIX)}
                            data["commits"].append(c)
                            if c["is_snapshot"]:
                                data["snapshots"].append(c)
                data["last_snapshot"] = data["snapshots"][0] if data["snapshots"] else None
                rf = git(["for-each-ref", "refs/openpath", "--sort=-creatordate",
                          "--format=%(objectname)%1f%(refname)%1f%(creatordate:unix)"], 10)
                for ln in _gout(rf).splitlines()[:30]:
                    parts = ln.split("\x1f")
                    if len(parts) >= 3:
                        data["safety_refs"].append({"hash": parts[0], "short": parts[0][:7], "ref": parts[1],
                                                    "ts": int(parts[2] or 0)})
            except OPError as e:
                data["error"] = e.message
    with GIT_LOCK:
        GIT_CACHE.update({"ts": time.time(), "data": data, "root": root})
    return data


def git_invalidate() -> None:
    with GIT_LOCK:
        GIT_CACHE["ts"] = 0.0


def git_snapshot(message: Optional[str], origin: dict, label: str = "Manual") -> Dict[str, Any]:
    root = ws_root()
    if not os.path.isdir(root):
        raise OPError("Workspace folder does not exist.", 409, "no_workspace")
    t0 = time.time()
    with GIT_LOCK:
        initialized = False
        if not git_is_repo(root):
            cp = git(["init"], 30)
            if cp.returncode != 0:
                raise OPError(f"git init failed: {_gerr(cp)}", 500, "git")
            initialized = True
            gi = os.path.join(root, ".gitignore")
            if not os.path.exists(gi):
                with open(gi, "w", encoding="utf-8") as f:
                    f.write(DEFAULT_GITIGNORE)
            log(f"Git Time Machine initialized a new repository in {root}", "system")
        cp = git(["add", "-A"], 300)
        if cp.returncode != 0:
            raise OPError(f"git add failed: {_gerr(cp)}", 500, "git")
        has_head = git(["rev-parse", "--verify", "HEAD"], 10).returncode == 0
        staged = git(["diff", "--cached", "--quiet"], 60).returncode != 0
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        msg = f"{SNAPSHOT_PREFIX} Pre-AI Snapshot \u00b7 {stamp} \u00b7 {label}"
        if message:
            msg += f" \u00b7 {message.strip()[:200]}"
        if not staged and has_head:
            head = _gout(git(["rev-parse", "HEAD"], 10))
            git_invalidate()
            return {"created": False, "reason": "Working tree is clean \u2014 current HEAD is already a checkpoint.",
                    "hash": head, "short": head[:7], "initialized": initialized}
        args = _IDENT + ["commit", "--no-verify", "-q", "-m", msg]
        if not staged:
            args.insert(len(_IDENT) + 1, "--allow-empty")
        cp = git(args, 300)
        if cp.returncode != 0:
            raise OPError(f"git commit failed: {_gerr(cp)}", 500, "git")
        head = _gout(git(["rev-parse", "HEAD"], 10))
        files = _gout(git(["show", "--name-only", "--pretty=format:", "HEAD"], 30)).splitlines()
        RUNTIME["last_auto_snapshot"] = time.time()
    git_invalidate()
    dur = (time.time() - t0) * 1000
    audit("GIT", f"snapshot {head[:7]} \u00b7 {label}", "OK", decision="AUTO" if origin.get("role") == "ai" else "OPERATOR",
          duration_ms=dur, origin=origin_label(origin), remote_addr=origin.get("ip", ""),
          detail={"hash": head, "message": msg, "files": files[:500], "initialized": initialized})
    return {"created": True, "hash": head, "short": head[:7], "message": msg, "files_changed": len(files),
            "files": files[:200], "initialized": initialized, "duration_ms": round(dur, 1)}


def git_rollback(commit: Optional[str], clean: bool, origin: dict) -> Dict[str, Any]:
    root = ws_root()
    if not git_is_repo(root):
        raise OPError("Workspace is not a Git repository yet. Create a snapshot first.", 409, "no_repo")
    t0 = time.time()
    with GIT_LOCK:
        st = git_status(force=True)
        target = (commit or "").strip()
        if not target:
            if not st["last_snapshot"]:
                raise OPError("No OpenPath snapshots exist yet to roll back to.", 404, "no_snapshot")
            target = st["last_snapshot"]["hash"]
        if not _HASH_RE.match(target):
            raise OPError("Invalid commit id.", 400, "bad_commit")
        if git(["cat-file", "-e", f"{target}^{{commit}}"], 10).returncode != 0:
            raise OPError(f"Commit {target} not found.", 404, "bad_commit")
        # Safety point: preserve the current state (even uncommitted work) under refs/openpath/
        safety = ""
        if st["dirty_count"]:
            git(["add", "-A"], 300)
            cp = git(_IDENT + ["commit", "--no-verify", "-q", "-m",
                               f"{SNAPSHOT_PREFIX} Pre-Rollback Safety Point \u00b7 {time.strftime('%Y-%m-%d %H:%M:%S')}"], 300)
            if cp.returncode == 0:
                safety = _gout(git(["rev-parse", "HEAD"], 10))
        elif st["head"]:
            safety = st["head"]
        if safety:
            git(["update-ref", f"refs/openpath/safety-{int(time.time())}", safety], 10)
        cp = git(["reset", "--hard", target], 300)
        if cp.returncode != 0:
            raise OPError(f"git reset failed: {_gerr(cp)}", 500, "git")
        cleaned: List[str] = []
        if clean:
            cc = git(["clean", "-fd"], 300)
            cleaned = [ln.replace("Removing ", "", 1) for ln in _gout(cc).splitlines()]
    git_invalidate()
    dur = (time.time() - t0) * 1000
    audit("GIT", f"rollback \u2192 {target[:7]}", "OK", decision="OPERATOR", duration_ms=dur,
          origin=origin_label(origin), detail={"target": target, "safety_ref": safety, "cleaned": cleaned[:500]})
    log(f"Workspace rolled back to {target[:7]} (safety point {safety[:7] or 'n/a'})", "system")
    return {"rolled_back_to": target, "short": target[:7], "safety_point": safety, "cleaned": cleaned[:200],
            "duration_ms": round(dur, 1)}


def git_show(commit: str) -> Dict[str, Any]:
    if not _HASH_RE.match(commit or ""):
        raise OPError("Invalid commit id.", 400, "bad_commit")
    cp = git(["show", "--name-status", "--pretty=format:%H%x1f%s%x1f%ct%x1f%an", commit], 30)
    if cp.returncode != 0:
        raise OPError(_gerr(cp) or "git show failed", 404, "bad_commit")
    lines = _gout(cp).splitlines()
    head = lines[0].split("\x1f") if lines else ["", "", "0", ""]
    files = []
    for ln in lines[1:]:
        if "\t" in ln:
            s, p = ln.split("\t", 1)
            files.append({"status": s, "path": p.replace("\t", " \u2192 ")})
    return {"hash": head[0], "subject": head[1] if len(head) > 1 else "",
            "ts": int(head[2]) if len(head) > 2 and head[2].isdigit() else 0,
            "author": head[3] if len(head) > 3 else "", "files": files}


def git_prune(origin: dict) -> Dict[str, Any]:
    if not git_is_repo():
        raise OPError("Workspace is not a Git repository.", 409, "no_repo")
    refs = git_status(force=True)["safety_refs"]
    removed = []
    for r in refs[20:]:
        if git(["update-ref", "-d", r["ref"]], 10).returncode == 0:
            removed.append(r["ref"])
    before = _gout(git(["count-objects", "-vH"], 30))
    cp = git(["gc", "--prune=now", "--quiet"], 600)
    after = _gout(git(["count-objects", "-vH"], 30))
    git_invalidate()
    audit("GIT", "prune / gc", "OK" if cp.returncode == 0 else "FAILED", decision="OPERATOR",
          origin=origin_label(origin), detail={"removed_refs": removed, "before": before, "after": after})
    return {"ok": cp.returncode == 0, "removed_refs": removed, "before": before, "after": after,
            "output": _gerr(cp)}


_SNAP_LOCK = threading.Lock()


def maybe_auto_snapshot(origin: dict, reason: str) -> None:
    if origin.get("role") != "ai" or CONFIG.get("git_auto_snapshot") != "batch" or not git_bin():
        return
    if not _SNAP_LOCK.acquire(blocking=False):
        return
    try:
        if time.time() - RUNTIME.get("last_auto_snapshot", 0) < 30:
            return
        r = git_snapshot(None, origin, label=f"Auto \u00b7 before {reason}")
        RUNTIME["last_auto_snapshot"] = time.time()
        if r.get("created"):
            log(f"Auto-snapshot {r['short']} created before AI {reason}", "system")
    except OPError as e:
        log(f"Auto-snapshot skipped: {e.message}", "stderr")
    finally:
        _SNAP_LOCK.release()


# =============================================================================
# CRUD engine
# =============================================================================
import stat as _stat  # noqa: E402


def atomic_write(abs_path: str, data: bytes) -> None:
    d = os.path.dirname(abs_path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".openpath-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if os.path.exists(abs_path):
            try:
                shutil.copymode(abs_path, tmp)
            except OSError:
                pass
        os.replace(tmp, abs_path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _rm_onerror(func: Any, path: str, exc: Any) -> None:
    try:
        os.chmod(path, _stat.S_IWRITE)
        func(path)
    except OSError:
        raise


def _content_bytes(content: Any, encoding: str) -> bytes:
    if content is None:
        raise OPError("'content' is required.", 400, "bad_request")
    if (encoding or "utf-8").lower() == "base64":
        try:
            return base64.b64decode(content, validate=True)
        except (ValueError, TypeError):
            raise OPError("content is not valid base64.", 400, "bad_request")
    return str(content).encode("utf-8")


def _read_existing(abs_path: str) -> Optional[bytes]:
    if os.path.isfile(abs_path):
        with open(abs_path, "rb") as f:
            return f.read()
    return None


def make_diff(rel: str, old: Optional[bytes], new: Optional[bytes]) -> Tuple[str, int, int]:
    if (old and is_binary_bytes(old)) or (new and is_binary_bytes(new)):
        return f"Binary file {rel}: {len(old or b'')} → {len(new or b'')} bytes\n", 0, 0
    a = decode_bytes(old).splitlines(keepends=True) if old is not None else []
    b = decode_bytes(new).splitlines(keepends=True) if new is not None else []
    if len(a) + len(b) > 60000:
        return (f"Large file {rel}: {len(a)} → {len(b)} lines (diff omitted for size)\n",
                max(0, len(b) - len(a)), max(0, len(a) - len(b)))
    lines = list(difflib.unified_diff(a, b, fromfile=("a/" + rel) if old is not None else "/dev/null",
                                      tofile=("b/" + rel) if new is not None else "/dev/null", n=3))
    added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    text = "".join(ln if ln.endswith("\n") else ln + "\n" for ln in lines)
    if not text:
        text = f"(no changes to {rel})\n"
    return text, added, removed


def apply_blocks(text: str, blocks: List[dict], replace_all: bool) -> str:
    for i, b in enumerate(blocks, 1):
        s = b.get("search")
        r = b.get("replace", "")
        if r is None:
            r = ""
        if not s:
            raise OPError(f"Patch block {i}: 'search' text is empty.", 400, "patch")
        ra = bool(b.get("replace_all", replace_all))
        n = text.count(s)
        if n == 0 and "\r\n" in text and "\r\n" not in s:
            s2, r2 = s.replace("\n", "\r\n"), str(r).replace("\n", "\r\n")
            n = text.count(s2)
            if n:
                s, r = s2, r2
        if n == 0:
            first = s.strip().splitlines()[0] if s.strip() else s
            hint = difflib.get_close_matches(first, text.splitlines(), n=1, cutoff=0.6)
            raise OPError(f"Patch block {i}: search text not found in file."
                          + (f" Closest line: {hint[0].strip()!r}" if hint else ""), 422, "patch_not_found")
        if n > 1 and not ra:
            raise OPError(f"Patch block {i}: search text matches {n} times. Add more surrounding context "
                          "or set replace_all=true.", 422, "patch_ambiguous")
        text = text.replace(s, str(r)) if ra else text.replace(s, str(r), 1)
    return text


def _normalize_batch(files: Any) -> List[dict]:
    items: List[dict] = []
    if isinstance(files, dict):
        for k, v in files.items():
            items.append({"path": k, "content": v, "encoding": "utf-8"})
    elif isinstance(files, list):
        for f in files:
            if not isinstance(f, dict) or "path" not in f:
                raise OPError("batch: each entry needs 'path' and 'content'.", 400, "bad_request")
            items.append({"path": f["path"], "content": f.get("content", ""), "encoding": f.get("encoding", "utf-8")})
    else:
        raise OPError("batch: 'files' must be an object {path: content} or a list.", 400, "bad_request")
    if not items:
        raise OPError("batch: no files supplied.", 400, "bad_request")
    if len(items) > 500:
        raise OPError("batch: too many files (max 500).", 400, "bad_request")
    return items


def crud_target(p: dict) -> str:
    op = p.get("op", "")
    if op == "batch":
        try:
            paths = [i["path"] for i in _normalize_batch(p.get("files"))]
        except OPError:
            paths = []
        return f"batch ({len(paths)} files): " + ", ".join(paths[:6]) + (" …" if len(paths) > 6 else "")
    return str(p.get("path") or ".")


def prepare_crud(p: dict) -> Dict[str, Any]:
    op = p["op"]
    items: List[dict] = []
    diffs: List[str] = []
    added = removed = 0
    editable: Optional[str] = None
    if op == "write":
        abs_p, rel = resolve_in_jail(p.get("path") or "")
        if rel == ".":
            raise OPError("write: a file path is required.", 400, "bad_request")
        guard_path(abs_p, rel, True)
        if os.path.isdir(abs_p):
            raise OPError(f"write: '{rel}' is a directory.", 400, "is_dir")
        new = _content_bytes(p.get("content"), p.get("encoding", "utf-8"))
        old = _read_existing(abs_p)
        d, a, r = make_diff(rel, old, new)
        diffs.append(d)
        added, removed = a, r
        items.append({"abs": abs_p, "rel": rel, "new": new, "old": old})
        if (p.get("encoding") or "utf-8").lower() != "base64" and len(new) <= 600_000:
            editable = new.decode("utf-8", errors="replace")
        summary = f"{'Create' if old is None else 'Overwrite'} {rel} (+{a} / -{r} lines)"
    elif op == "patch":
        abs_p, rel = resolve_in_jail(p.get("path") or "")
        guard_path(abs_p, rel, True)
        old = _read_existing(abs_p)
        if old is None:
            raise OPError(f"patch: file '{rel}' does not exist.", 404, "not_found")
        if is_binary_bytes(old):
            raise OPError("patch: cannot patch a binary file.", 400, "binary")
        blocks = p.get("blocks") or [{"search": p.get("search"), "replace": p.get("replace", "")}]
        if not isinstance(blocks, list):
            raise OPError("patch: 'blocks' must be a list of {search, replace}.", 400, "bad_request")
        new_text = apply_blocks(decode_bytes(old), blocks, bool(p.get("replace_all")))
        new = new_text.encode("utf-8")
        d, a, r = make_diff(rel, old, new)
        diffs.append(d)
        added, removed = a, r
        items.append({"abs": abs_p, "rel": rel, "new": new, "old": old})
        summary = f"Patch {rel} ({len(blocks)} block(s), +{a} / -{r})"
    elif op == "batch":
        seen = set()
        for it in _normalize_batch(p.get("files")):
            abs_p, rel = resolve_in_jail(it["path"])
            if rel == ".":
                raise OPError("batch: empty file path.", 400, "bad_request")
            guard_path(abs_p, rel, True)
            if os.path.isdir(abs_p):
                raise OPError(f"batch: '{rel}' is a directory.", 400, "is_dir")
            key = os.path.normcase(abs_p)
            if key in seen:
                raise OPError(f"batch: duplicate path '{rel}'.", 400, "bad_request")
            seen.add(key)
            new = _content_bytes(it.get("content", ""), it.get("encoding", "utf-8"))
            old = _read_existing(abs_p)
            d, a, r = make_diff(rel, old, new)
            diffs.append(d)
            added += a
            removed += r
            items.append({"abs": abs_p, "rel": rel, "new": new, "old": old})
        summary = f"Batch write {len(items)} file(s) (+{added} / -{removed})"
    elif op == "delete":
        abs_p, rel = resolve_in_jail(p.get("path") or "")
        if rel == ".":
            raise OPError("delete: refusing to delete the workspace root itself.", 403, "root")
        guard_path(abs_p, rel, True)
        if not os.path.lexists(abs_p):
            raise OPError(f"delete: '{rel}' does not exist.", 404, "not_found")
        is_dir = os.path.isdir(abs_p) and not os.path.islink(abs_p)
        if is_dir:
            files: List[str] = []
            for dp, dn, fn in os.walk(abs_p):
                for f in fn:
                    files.append(os.path.relpath(os.path.join(dp, f), ws_root()).replace(os.sep, "/"))
                    if len(files) >= 5000:
                        break
                if len(files) >= 5000:
                    break
            diffs.append(f"Deleting directory {rel}/ ({len(files)}{'+' if len(files) >= 5000 else ''} files)\n"
                         + "".join(f"- {f}\n" for f in files[:300]) + ("…\n" if len(files) > 300 else ""))
            removed = len(files)
            summary = f"Delete directory {rel}/ ({len(files)} files)"
        else:
            old = _read_existing(abs_p)
            if old is not None and len(old) < 400_000:
                d, a, r = make_diff(rel, old, None)
            else:
                d, a, r = f"Deleting file {rel} ({len(old or b'')} bytes)\n", 0, 1
            diffs.append(d)
            removed = r
            summary = f"Delete file {rel}"
        items.append({"abs": abs_p, "rel": rel, "is_dir": is_dir})
    elif op == "mkdir":
        abs_p, rel = resolve_in_jail(p.get("path") or "")
        guard_path(abs_p, rel, True)
        items.append({"abs": abs_p, "rel": rel})
        diffs.append(f"Create directory {rel}/\n")
        summary = f"Create directory {rel}/"
    else:
        raise OPError(f"Unsupported op '{op}'.", 400, "bad_op")
    diff = "".join(diffs)
    return {"op": op, "items": items, "diff": diff,
            "stats": {"added": added, "removed": removed, "files": len(items)},
            "summary": summary, "editable": editable}


def apply_crud(prep: Dict[str, Any]) -> Dict[str, Any]:
    op = prep["op"]
    items = prep["items"]
    if op == "mkdir":
        os.makedirs(items[0]["abs"], exist_ok=True)
        return {"path": items[0]["rel"], "created": True}
    if op == "delete":
        it = items[0]
        if it["is_dir"]:
            shutil.rmtree(it["abs"], onerror=_rm_onerror)
        else:
            try:
                os.remove(it["abs"])
            except PermissionError:
                os.chmod(it["abs"], _stat.S_IWRITE)
                os.remove(it["abs"])
        return {"path": it["rel"], "deleted": True, "type": "dir" if it["is_dir"] else "file"}
    if op in ("write", "patch"):
        it = items[0]
        atomic_write(it["abs"], it["new"])
        return {"path": it["rel"], "bytes": len(it["new"]), "created": it["old"] is None,
                "diff_stats": prep["stats"]}
    if op == "batch":
        done: List[dict] = []
        try:
            for it in items:
                atomic_write(it["abs"], it["new"])
                done.append(it)
        except Exception as e:
            for it in reversed(done):
                try:
                    if it["old"] is None:
                        os.remove(it["abs"])
                    else:
                        atomic_write(it["abs"], it["old"])
                except OSError:
                    pass
            raise OPError(f"batch failed and was rolled back: {e}", 500, "batch_failed")
        return {"files": [{"path": it["rel"], "bytes": len(it["new"]), "created": it["old"] is None}
                          for it in items], "count": len(items), "diff_stats": prep["stats"]}
    raise OPError(f"Unsupported op '{op}'.", 400, "bad_op")


def do_read(p: dict) -> Dict[str, Any]:
    abs_p, rel = resolve_in_jail(p.get("path") or "")
    guard_path(abs_p, rel, False)
    if not os.path.exists(abs_p):
        raise OPError(f"read: '{rel}' does not exist.", 404, "not_found")
    if os.path.isdir(abs_p):
        raise OPError(f"read: '{rel}' is a directory. Use list or tree.", 400, "is_dir")
    size = os.path.getsize(abs_p)
    cfg_cap = int(CONFIG.get("max_read_bytes", 2 * 1024 * 1024))
    cap = int(min(cfg_cap, p.get("max_bytes") or cfg_cap))
    with open(abs_p, "rb") as f:
        data = f.read(cap + 1)
    truncated = len(data) > cap
    data = data[:cap]
    binary = is_binary_bytes(data)
    enc = (p.get("encoding") or "utf-8").lower()
    out: Dict[str, Any] = {"path": rel, "size": size, "truncated": truncated, "binary": binary,
                           "mtime": os.path.getmtime(abs_p)}
    if enc == "base64" or binary:
        out["encoding"] = "base64"
        out["content"] = base64.b64encode(data).decode("ascii")
    else:
        text = decode_bytes(data)
        out["encoding"] = "utf-8"
        out["content"] = text
        out["lines"] = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    return out


def do_stat(p: dict) -> Dict[str, Any]:
    abs_p, rel = resolve_in_jail(p.get("path") or ".")
    if not os.path.lexists(abs_p):
        return {"path": rel, "exists": False}
    st = os.stat(abs_p)
    return {"path": rel, "exists": True, "type": "dir" if os.path.isdir(abs_p) else "file",
            "size": st.st_size, "mtime": st.st_mtime, "protected": bool(is_protected(rel))}


def do_list(p: dict) -> Dict[str, Any]:
    abs_p, rel = resolve_in_jail(p.get("path") or ".")
    if not os.path.isdir(abs_p):
        raise OPError(f"list: '{rel}' is not a directory.", 400, "not_dir")
    show_all = bool(p.get("show_all"))
    excluded = set(CONFIG.get("excluded_dirs", []))
    entries = []
    with os.scandir(abs_p) as it:
        for e in it:
            if e.name == ".git" and not show_all:
                continue
            if e.name in excluded and not show_all:
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            crel = e.name if rel == "." else f"{rel}/{e.name}"
            entries.append({"name": e.name, "path": crel, "type": "dir" if is_dir else "file",
                            "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime})
            if len(entries) >= 5000:
                break
    entries.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    return {"path": rel, "entries": entries, "count": len(entries)}


def _load_gitignore(root: str) -> List[str]:
    gi = os.path.join(root, ".gitignore")
    pats: List[str] = []
    if os.path.isfile(gi):
        try:
            for ln in open(gi, encoding="utf-8", errors="replace"):
                ln = ln.strip()
                if ln and not ln.startswith("#"):
                    pats.append(ln)
        except OSError:
            pass
    return pats


def _gi_match(relp: str, is_dir: bool, pats: List[str]) -> bool:
    res = False
    base = relp.rsplit("/", 1)[-1]
    for pat in pats:
        neg = pat.startswith("!")
        p = pat[1:] if neg else pat
        dir_only = p.endswith("/")
        p = p.rstrip("/")
        if dir_only and not is_dir:
            continue
        anchored = p.startswith("/") or "/" in p
        p = p.lstrip("/")
        if anchored:
            m = fnmatch.fnmatch(relp, p) or fnmatch.fnmatch(relp, p.replace("**/", ""))
        else:
            m = fnmatch.fnmatch(base, p)
        if m:
            res = not neg
    return res


def do_tree(p: dict) -> Dict[str, Any]:
    abs_p, rel = resolve_in_jail(p.get("path") or ".")
    if not os.path.isdir(abs_p):
        raise OPError(f"tree: '{rel}' is not a directory.", 400, "not_dir")
    root = ws_root()
    depth = int(clamp(p.get("depth", 4), 1, 25, 4))
    show_all = bool(p.get("show_all"))
    max_entries = int(clamp(p.get("max_entries", 3000), 50, 20000, 3000))
    excluded = set(CONFIG.get("excluded_dirs", []))
    files_set: Optional[set] = None
    dirs_set: set = set()
    gi: List[str] = []
    if not show_all:
        if git_bin() and git_is_repo(root):
            try:
                cp = git(["ls-files", "-co", "--exclude-standard", "-z"], 60)
                if cp.returncode == 0:
                    files_set = set(x for x in decode_bytes(cp.stdout).split("\x00") if x)
                    for f in files_set:
                        parts = f.split("/")
                        for i in range(1, len(parts)):
                            dirs_set.add("/".join(parts[:i]))
            except OPError:
                files_set = None
        if files_set is None:
            gi = _load_gitignore(root)
    counter = [0]
    truncated = [False]

    def walk(dabs: str, drel: str, level: int) -> List[dict]:
        out: List[dict] = []
        try:
            with os.scandir(dabs) as it:
                entries = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            return out
        for e in entries:
            if truncated[0]:
                break
            name = e.name
            if name == ".git":
                continue
            crel = name if drel == "." else f"{drel}/{name}"
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not show_all:
                if name in excluded:
                    continue
                if files_set is not None:
                    if is_dir and crel not in dirs_set:
                        continue
                    if not is_dir and crel not in files_set:
                        continue
                elif gi and _gi_match(crel, is_dir, gi):
                    continue
            counter[0] += 1
            if counter[0] > max_entries:
                truncated[0] = True
                break
            if is_dir:
                node: Dict[str, Any] = {"name": name, "path": crel, "type": "dir"}
                node["children"] = walk(e.path, crel, level + 1) if level < depth else None
            else:
                try:
                    size = e.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                node = {"name": name, "path": crel, "type": "file", "size": size}
            out.append(node)
        return out

    children = walk(abs_p, rel, 1)
    return {"root": os.path.basename(root) or root, "path": rel, "children": children,
            "count": counter[0], "truncated": truncated[0], "gitignore_aware": not show_all,
            "source": "git ls-files" if files_set is not None else ("gitignore" if gi else "filesystem")}


READ_HANDLERS = {"read": do_read, "list": do_list, "tree": do_tree, "stat": do_stat}


# =============================================================================
# Tasks (approval queue + async execution)
# =============================================================================
TASKS: Dict[str, Dict[str, Any]] = {}
TASK_LOCK = threading.RLock()


def new_task(kind: str, op: str, payload: dict, origin: dict, status: str,
             preview: Optional[dict] = None, summary: str = "") -> Dict[str, Any]:
    tid = "tsk_" + secrets.token_hex(6)
    t = {"id": tid, "kind": kind, "op": op, "status": status, "created": time.time(), "updated": time.time(),
         "origin": {"agent": origin.get("agent", ""), "ip": origin.get("ip", ""), "role": origin.get("role", "")},
         "payload": payload, "preview": preview or {}, "summary": summary, "result": None, "error": "",
         "decision": "QUEUED" if status == "PENDING" else "AUTO", "edited": False, "mode": CONFIG.get("mode")}
    with TASK_LOCK:
        TASKS[tid] = t
        if len(TASKS) > 400:
            finished = sorted((x for x in TASKS.values() if x["status"] in FINAL_TASK_STATES),
                              key=lambda x: x["updated"])
            for x in finished[: len(TASKS) - 400]:
                TASKS.pop(x["id"], None)
    return t


def task_public(t: Dict[str, Any], full: bool = True) -> Dict[str, Any]:
    pl = t["payload"]
    if t["kind"] == "exec":
        payload = {k: pl.get(k) for k in ("cmd", "cwd", "background", "shell", "timeout")}
    else:
        payload = {"op": pl.get("op"), "path": pl.get("path")}
        if pl.get("op") == "batch":
            try:
                payload["files"] = [i["path"] for i in _normalize_batch(pl.get("files"))]
            except OPError:
                payload["files"] = []
    d = {k: t[k] for k in ("id", "kind", "op", "status", "created", "updated", "origin", "summary", "error",
                           "decision", "edited", "mode")}
    d["payload"] = payload
    d["result"] = t["result"]
    if full:
        d["preview"] = t["preview"]
        if t["kind"] == "exec":
            d["whitelisted"] = is_whitelisted(pl.get("cmd", ""))
    return d


def run_task(t: Dict[str, Any]) -> None:
    t["status"] = "RUNNING"
    t["updated"] = time.time()
    decision = "APPROVED" if t["decision"] == "APPROVED" else ("OPERATOR" if t["origin"].get("role") == "ui" else "AUTO")
    try:
        if t["kind"] == "exec":
            r = process_exec(dict(t["payload"], wait=True), t["origin"], force=True, decision=decision)
        else:
            r = process_crud(dict(t["payload"]), t["origin"], force=True, decision=decision)
        t["result"] = r.get("result")
        t["status"] = "DONE"
    except OPError as e:
        t["status"] = "BLOCKED" if e.status in (403, 423) else "FAILED"
        t["error"] = e.message
    except Exception as e:  # pragma: no cover
        t["status"] = "FAILED"
        t["error"] = f"{type(e).__name__}: {e}"
    t["updated"] = time.time()


def approve_task(tid: str, command: Optional[str], content: Optional[str], whitelist: bool,
                 who: dict) -> Dict[str, Any]:
    with TASK_LOCK:
        t = TASKS.get(tid)
        if not t:
            raise OPError("Task not found.", 404, "not_found")
        if t["status"] != "PENDING":
            raise OPError(f"Task is already {t['status']}.", 409, "not_pending")
        if RUNTIME["crushed"]:
            raise OPError("System is in lockdown. Rearm first.", 423, "crushed")
        t["status"] = "APPROVED"
        t["decision"] = "APPROVED"
        t["updated"] = time.time()
    payload = dict(t["payload"])
    if t["kind"] == "exec" and command is not None and command.strip() and command.strip() != payload.get("cmd"):
        payload["cmd"] = command.strip()
        t["edited"] = True
    if t["kind"] == "crud" and t["op"] == "write" and content is not None:
        orig = t["preview"].get("editable")
        if orig is None or content != orig:
            payload["content"] = content
            payload["encoding"] = "utf-8"
            t["edited"] = True
    if whitelist and t["kind"] == "exec":
        cmd_norm = " ".join(payload["cmd"].split())
        with CONFIG_LOCK:
            if cmd_norm.lower() not in [w.lower() for w in CONFIG["whitelist"]]:
                CONFIG["whitelist"].append(cmd_norm)
                save_config()
        audit("CONFIG", f"whitelist += {cmd_norm}", "OK", decision="OPERATOR", origin="Operator")
    t["payload"] = payload
    log(f"Operator APPROVED {t['summary']}{' (edited)' if t['edited'] else ''}", "system")
    threading.Thread(target=run_task, args=(t,), daemon=True).start()
    return task_public(t)


def reject_task(tid: str, reason: str, who: dict) -> Dict[str, Any]:
    with TASK_LOCK:
        t = TASKS.get(tid)
        if not t:
            raise OPError("Task not found.", 404, "not_found")
        if t["status"] != "PENDING":
            raise OPError(f"Task is already {t['status']}.", 409, "not_pending")
        t["status"] = "REJECTED"
        t["decision"] = "REJECTED"
        t["error"] = reason or "Rejected by the operator."
        t["updated"] = time.time()
    audit("EXEC" if t["kind"] == "exec" else t["op"].upper(), t["summary"], "REJECTED", decision="REJECTED",
          origin=t["origin"].get("agent", ""), remote_addr=t["origin"].get("ip", ""),
          detail={"task_id": tid, "reason": t["error"]})
    return task_public(t)


def expire_tasks() -> None:
    limit = float(CONFIG.get("approval_timeout", 3600))
    now = time.time()
    with TASK_LOCK:
        for t in TASKS.values():
            if t["status"] == "PENDING" and now - t["created"] > limit:
                t["status"] = "EXPIRED"
                t["decision"] = "EXPIRED"
                t["error"] = f"No operator decision within {int(limit)}s."
                t["updated"] = now
                audit("EXEC" if t["kind"] == "exec" else t["op"].upper(), t["summary"], "EXPIRED",
                      decision="EXPIRED", origin=t["origin"].get("agent", ""))


def pending_tasks() -> List[Dict[str, Any]]:
    with TASK_LOCK:
        items = sorted(TASKS.values(), key=lambda x: x["created"])
    return [task_public(t) for t in items if t["status"] == "PENDING"]


def recent_tasks(n: int = 15) -> List[Dict[str, Any]]:
    with TASK_LOCK:
        items = sorted((x for x in TASKS.values() if x["status"] != "PENDING"), key=lambda x: -x["updated"])[:n]
    return [task_public(t, full=False) for t in items]


# =============================================================================
# High-level request processing (shared by AI API, approvals and the dashboard)
# =============================================================================
def process_crud(p: dict, who: dict, force: bool = False, decision: Optional[str] = None) -> Dict[str, Any]:
    op = (p.get("op") or "").lower().strip()
    p["op"] = op
    t0 = time.time()
    dec = decision or ("OPERATOR" if who.get("role") == "ui" else "AUTO")
    target = crud_target(p)
    try:
        if op not in PERM_FOR_OP:
            raise OPError(f"Unknown op '{op}'. Use one of: {', '.join(sorted(PERM_FOR_OP))}.", 400, "bad_op")
        perm = PERM_FOR_OP[op]
        if not CONFIG["permissions"].get(perm, False):
            raise OPError(f"'{op}' is disabled: permission '{perm}' is OFF in OpenPath settings.", 403, "permission")
        if op in MUTATING_OPS and CONFIG.get("workspace_locked"):
            raise OPError("The workspace is locked (read-only). The operator must unlock it.", 423, "locked")
        if op in MUTATING_OPS:
            refuse_goal_edit(p, who)
        if op in READ_OPS:
            result = READ_HANDLERS[op](p)
            audit(op.upper(), target, "OK", decision=dec, duration_ms=(time.time() - t0) * 1000,
                  origin=origin_label(who), remote_addr=who.get("ip", ""),
                  detail={"path": result.get("path"), "size": result.get("size"), "count": result.get("count")},
                  quiet=True)
            return {"ok": True, "status": "DONE", "result": result}
        prep = prepare_crud(p)
        if not force and who.get("role") == "ai" and needs_approval("crud", op):
            preview = {"diff": truncate(prep["diff"], 400_000)[0], "stats": prep["stats"],
                       "editable": prep["editable"]}
            t = new_task("crud", op, p, who, "PENDING", preview=preview, summary=prep["summary"])
            audit(op.upper(), target, "QUEUED", decision="QUEUED", duration_ms=(time.time() - t0) * 1000,
                  origin=origin_label(who), remote_addr=who.get("ip", ""),
                  detail={"task_id": t["id"], "stats": prep["stats"], "diff": preview["diff"][:200_000]})
            log(f"⏸ Approval needed ({CONFIG['mode']}): {prep['summary']}", "system")
            return {"ok": True, "status": "PENDING", "task_id": t["id"], "diff_stats": prep["stats"],
                    "message": "Queued for operator approval in the OpenPath dashboard. "
                               f"Poll GET /api/tasks/{t['id']} until it is DONE/REJECTED."}
        maybe_auto_snapshot(who, op)
        result = apply_crud(prep)
        git_invalidate()
        _capture_goal(prep, who)
        _note_action(who, prep.get("summary") or op)
        audit(op.upper(), target, "OK", decision=dec, duration_ms=(time.time() - t0) * 1000,
              origin=origin_label(who), remote_addr=who.get("ip", ""),
              detail={"diff": truncate(prep["diff"], 200_000)[0], "stats": prep["stats"], "result": result})
        return {"ok": True, "status": "DONE", "result": result}
    except OPError as e:
        st = "BLOCKED" if e.status in (403, 423) else "ERROR"
        if st == "BLOCKED":
            with RUNTIME_LOCK:
                RUNTIME["blocked"] += 1
        _note_action(who, f"Blocked: {e.message}")
        audit(op.upper() if op else "CRUD", target, st, decision=dec, duration_ms=(time.time() - t0) * 1000,
              origin=origin_label(who), remote_addr=who.get("ip", ""),
              detail={"error": e.message, "code": e.code, **{k: str(v) for k, v in e.extra.items()}})
        raise
    except OSError as e:
        audit(op.upper() if op else "CRUD", target, "ERROR", decision=dec, origin=origin_label(who),
              remote_addr=who.get("ip", ""), detail={"error": str(e)})
        raise OPError(f"Filesystem error: {e}", 500, "os_error")


def process_exec(p: dict, who: dict, force: bool = False, decision: Optional[str] = None) -> Dict[str, Any]:
    cmd = (p.get("cmd") or "").strip()
    t0 = time.time()
    is_ui = who.get("role") == "ui"
    dec = decision or ("OPERATOR" if is_ui else "AUTO")
    try:
        if not cmd:
            raise OPError("'cmd' is required.", 400, "bad_request")
        if len(cmd) > 20000:
            raise OPError("Command too long (max 20000 chars).", 400, "bad_request")
        if CONFIG.get("workspace_locked") and not is_ui:
            raise OPError("The workspace is locked (read-only). Terminal execution is disabled.", 423, "locked")
        if not CONFIG["permissions"].get("allow_exec", False) and not is_ui:
            raise OPError("Terminal execution is disabled: permission 'allow_exec' is OFF.", 403, "permission")
        hit = blacklist_hit(cmd)
        if hit:
            raise OPError(f"Blocked by Safety Shield ({hit}).", 403, "blacklist")
        cwd_abs, cwd_rel = resolve_in_jail(p.get("cwd") or ".")
        if not os.path.isdir(cwd_abs):
            raise OPError(f"cwd '{cwd_rel}' is not a directory.", 400, "not_dir")
        if CONFIG.get("strict_path_guard", True) and not is_ui:
            v = path_guard(cmd, cwd_abs)
            if v:
                raise OPError(f"Blocked by Path Jail: {v}.", 403, "jail")
        shell = p.get("shell") or CONFIG.get("shell", "auto")
        resolve_shell(shell)  # validate early
        timeout = clamp(p.get("timeout") or CONFIG.get("timeout", 120), 1, 7200, 120)
        background = bool(p.get("background"))
        if not force and not is_ui and needs_approval("exec", "exec", cmd):
            t = new_task("exec", "exec", {"cmd": cmd, "cwd": cwd_rel, "background": background, "shell": shell,
                                          "timeout": timeout}, who, "PENDING",
                         preview={"command": cmd, "cwd": cwd_rel, "background": background, "shell": shell},
                         summary=f"{'Start daemon' if background else 'Run'}: {cmd[:200]}")
            audit("EXEC", cmd, "QUEUED", decision="QUEUED", origin=origin_label(who), remote_addr=who.get("ip", ""),
                  detail={"task_id": t["id"], "cwd": cwd_rel, "background": background})
            log(f"⏸ Approval needed ({CONFIG['mode']}): {cmd[:200]}", "system")
            return {"ok": True, "status": "PENDING", "task_id": t["id"],
                    "message": "Queued for operator approval in the OpenPath dashboard. "
                               f"Poll GET /api/tasks/{t['id']} until it is DONE/REJECTED."}
        if not is_ui and not is_whitelisted(cmd):
            maybe_auto_snapshot(who, "command")
        if background:
            res = start_background(cmd, cwd_abs, cwd_rel, shell, who)
            _note_action(who, f"Started `{cmd[:180]}` in the background (pid {res.get('pid')})")
            audit("EXEC", cmd, "STARTED", decision=dec, duration_ms=(time.time() - t0) * 1000,
                  origin=origin_label(who), remote_addr=who.get("ip", ""),
                  detail={"cwd": cwd_rel, "background": True, "pid": res["pid"], "shell": res["shell"]})
            return {"ok": True, "status": "DONE", "result": res}
        if p.get("wait") is False:
            t = new_task("exec", "exec", {"cmd": cmd, "cwd": cwd_rel, "background": False, "shell": shell,
                                          "timeout": timeout}, who, "RUNNING", summary=f"Run: {cmd[:200]}")
            threading.Thread(target=run_task, args=(t,), daemon=True).start()
            return {"ok": True, "status": "RUNNING", "task_id": t["id"],
                    "message": f"Running asynchronously. Poll GET /api/tasks/{t['id']}."}
        res = run_sync(cmd, cwd_abs, cwd_rel, timeout, shell, who)
        status = "TIMEOUT" if res["timed_out"] else ("OK" if res["exit_code"] == 0 else "FAILED")
        _note_action(who, f"Ran `{cmd[:180]}` — exit {res['exit_code']}")
        audit("EXEC", cmd, status, decision=dec, duration_ms=res["duration_ms"], exit_code=res["exit_code"],
              origin=origin_label(who), remote_addr=who.get("ip", ""),
              detail={"cwd": cwd_rel, "shell": res["shell"], "pid": res["pid"],
                      "stdout": truncate(res["stdout"], 65536)[0], "stderr": truncate(res["stderr"], 65536)[0],
                      "timed_out": res["timed_out"]})
        return {"ok": True, "status": "DONE", "result": res}
    except OPError as e:
        st = "BLOCKED" if e.status in (403, 423) else "ERROR"
        if st == "BLOCKED":
            with RUNTIME_LOCK:
                RUNTIME["blocked"] += 1
            log(f"⛔ BLOCKED: {cmd[:200]} — {e.message}", "stderr", origin_label(who))
        _note_action(who, f"Blocked: {e.message}")
        audit("EXEC", cmd or "(empty)", st, decision=dec, duration_ms=(time.time() - t0) * 1000,
              origin=origin_label(who), remote_addr=who.get("ip", ""),
              detail={"error": e.message, "code": e.code, "cwd": p.get("cwd"),
                      **{k: str(v) for k, v in e.extra.items()}})
        raise


# =============================================================================
# Tunnel Manager (Cloudflare Quick/Named + Ngrok + Custom)
# =============================================================================
CF_URL_RE = re.compile(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com")
NGROK_URL_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.(?:ngrok-free\.app|ngrok-free\.dev|ngrok\.app|ngrok\.dev|ngrok\.io)")
_VERSION_CACHE: Dict[str, str] = {}


def _arch() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "amd64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    if m.startswith("arm"):
        return "arm"
    return "386" if m in ("i386", "i686", "x86") else "amd64"


def find_binary(name: str, configured: str = "") -> Optional[str]:
    if configured:
        p = os.path.expandvars(os.path.expanduser(configured.strip().strip('"')))
        return p if os.path.isfile(p) else None
    exe = name + (".exe" if IS_WIN else "")
    w = shutil.which(name)
    if w:
        return w
    cands = [Path.home() / ".local" / "bin" / exe, Path("/opt/homebrew/bin") / exe, Path("/usr/local/bin") / exe,
             Path.home() / "bin" / exe, APP_DIR / "bin" / exe]
    if IS_WIN:
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands += [Path(base) / name / exe, Path(base) / "Cloudflare" / name / exe,
                          Path(base) / "Microsoft" / "WinGet" / "Links" / exe]
        la = os.environ.get("LOCALAPPDATA")
        if la:
            cands += [Path(p) for p in glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", f"*{name}*", "**", exe),
                                                  recursive=True)]
    for c in cands:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    return None


def binary_version(path: Optional[str]) -> str:
    if not path:
        return ""
    if path in _VERSION_CACHE:
        return _VERSION_CACHE[path]
    proc = None
    try:
        kw: Dict[str, Any] = {"creationflags": 0x08000000} if IS_WIN else {}
        proc = subprocess.Popen([path, "--version"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
        try:
            out, _ = proc.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            # On Windows, killing a .bat leaves the child holding the pipe, and
            # communicate() with no timeout then waits forever. Kill the tree.
            kill_tree(proc.pid, wait=False)
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            _VERSION_CACHE[path] = ""
            return ""
        v = decode_bytes(out or b"").strip().splitlines()
        _VERSION_CACHE[path] = v[0][:120] if v else ""
    except OSError:
        _VERSION_CACHE[path] = ""
    return _VERSION_CACHE[path]


def install_hint(name: str) -> Dict[str, Any]:
    arch = _arch()
    cmds: List[Dict[str, Any]] = []
    if name == "cloudflare":
        docs = "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
        if IS_WIN:
            cmds.append({"label": "winget (Windows 10/11)", "runnable": True,
                         "cmd": "winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements"})
            cmds.append({"label": "Chocolatey", "runnable": False, "cmd": "choco install cloudflared"})
        elif IS_MAC:
            cmds.append({"label": "Homebrew", "runnable": True, "cmd": "brew install cloudflared"})
        else:
            cmds.append({"label": "Direct download to ~/.local/bin (no sudo)", "runnable": True,
                         "cmd": f"mkdir -p ~/.local/bin && curl -fsSL -o ~/.local/bin/cloudflared "
                                f"https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch} "
                                f"&& chmod +x ~/.local/bin/cloudflared && ~/.local/bin/cloudflared --version"})
            cmds.append({"label": "Debian/Ubuntu package", "runnable": False,
                         "cmd": f"curl -fsSL -o /tmp/cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch}.deb && sudo dpkg -i /tmp/cloudflared.deb"})
    else:
        docs = "https://ngrok.com/download"
        if IS_WIN:
            cmds.append({"label": "winget (Windows 10/11)", "runnable": True,
                         "cmd": "winget install --id Ngrok.Ngrok -e --accept-source-agreements --accept-package-agreements"})
            cmds.append({"label": "Chocolatey", "runnable": False, "cmd": "choco install ngrok"})
        elif IS_MAC:
            cmds.append({"label": "Homebrew", "runnable": True, "cmd": "brew install ngrok"})
        else:
            cmds.append({"label": "Direct download to ~/.local/bin (no sudo)", "runnable": True,
                         "cmd": f"mkdir -p ~/.local/bin && curl -fsSL https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-{arch}.tgz "
                                f"| tar -xz -C ~/.local/bin && ~/.local/bin/ngrok version"})
            cmds.append({"label": "Snap", "runnable": False, "cmd": "sudo snap install ngrok"})
        cmds.append({"label": "Then add your free authtoken (from dashboard.ngrok.com)", "runnable": False,
                     "cmd": "ngrok config add-authtoken <YOUR_TOKEN>"})
    return {"os": "windows" if IS_WIN else ("macos" if IS_MAC else "linux"), "arch": arch, "commands": cmds,
            "docs": docs}


def http_probe(url: str, timeout: float = 8.0) -> Dict[str, Any]:
    target = url.rstrip("/") + "/api/ping"
    req = urllib.request.Request(target, headers={"User-Agent": "OpenPath-Probe/1.0",
                                                  "ngrok-skip-browser-warning": "true"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(2000).decode("utf-8", "replace")
            ms = (time.perf_counter() - t0) * 1000
            ok = '"openpath"' in body.lower() or "openpath" in body.lower()
            return {"url": url, "ok": ok, "status": r.status, "latency_ms": round(ms, 1),
                    "error": "" if ok else "Unexpected response (not OpenPath)"}
    except urllib.error.HTTPError as e:
        return {"url": url, "ok": False, "status": e.code, "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"url": url, "ok": False, "status": 0, "latency_ms": None, "error": str(getattr(e, "reason", e))}


class Tunnel:
    def __init__(self, name: str, label: str) -> None:
        self.name = name
        self.label = label
        self.status = "stopped"
        self.url = ""
        self.proc: Optional[subprocess.Popen] = None
        self.pid: Optional[int] = None
        self.started: Optional[float] = None
        self.online_since: Optional[float] = None
        self.latency_ms: Optional[float] = None
        self.last_ping: Optional[float] = None
        self.error = ""
        self.log: deque = deque(maxlen=400)
        self.want = False
        self.restarts = 0
        self.lock = threading.RLock()

    def add_log(self, line: str) -> None:
        line = strip_ansi(line).rstrip()
        if not line:
            return
        self.log.append(f"{time.strftime('%H:%M:%S')}  {line}")
        log(line, "tunnel", self.name)


class TunnelManager:
    def __init__(self) -> None:
        self.t: Dict[str, Tunnel] = {"cloudflare": Tunnel("cloudflare", "Cloudflare Tunnel"),
                                     "ngrok": Tunnel("ngrok", "Ngrok Tunnel")}

    def binary(self, name: str) -> Optional[str]:
        tc = CONFIG.get("tunnel", {})
        if name == "cloudflare":
            return find_binary("cloudflared", tc.get("cloudflared_path", ""))
        return find_binary("ngrok", tc.get("ngrok_path", ""))

    def info(self, name: str) -> Dict[str, Any]:
        t = self.t[name]
        b = self.binary(name)
        alive = bool(t.proc and t.proc.poll() is None)
        tc = CONFIG.get("tunnel", {})
        st = t.status
        if not b and st in ("stopped", "missing"):
            st = "missing"
        return {"name": name, "label": t.label, "status": st, "url": t.url, "pid": t.pid if alive else None,
                "started": t.started, "uptime": round(time.time() - t.started, 1) if (alive and t.started) else 0,
                "latency_ms": t.latency_ms, "last_ping": t.last_ping, "error": t.error, "binary": b or "",
                "available": bool(b), "version": binary_version(b) if b else "", "log_tail": list(t.log)[-60:],
                "install": None if b else install_hint(name), "restarts": t.restarts,
                "mode": tc.get("cf_mode", "quick") if name == "cloudflare" else "http",
                "has_authtoken": bool(tc.get("ngrok_authtoken")) if name == "ngrok" else None}

    def start(self, name: str, origin: Optional[dict] = None, _reconnect: bool = False) -> Dict[str, Any]:
        if name not in self.t:
            raise OPError("Unknown tunnel provider. Use 'cloudflare' or 'ngrok'.", 400, "bad_provider")
        if RUNTIME["crushed"]:
            raise OPError("System is in lockdown (crushed). Rearm before starting tunnels.", 423, "crushed")
        t = self.t[name]
        tc = CONFIG["tunnel"]
        with t.lock:
            if t.proc and t.proc.poll() is None:
                return self.info(name)
            if not tc.get("run_simultaneous", True) and not _reconnect:
                for other in self.t:
                    if other != name:
                        self.stop(other, quiet=True)
            b = self.binary(name)
            if not b:
                t.status = "missing"
                t.error = f"{'cloudflared' if name == 'cloudflare' else 'ngrok'} binary not found."
                raise OPError(t.error + " Install it from the Tunnel popup.", 404, "binary_missing",
                              install=install_hint(name))
            env = os.environ.copy()
            port = NET["port"]
            if name == "cloudflare":
                if tc.get("cf_mode") == "named":
                    if not tc.get("cf_tunnel_token"):
                        raise OPError("Named tunnel mode needs a Cloudflare tunnel token (Settings → Tunnels).",
                                      400, "no_token")
                    env["TUNNEL_TOKEN"] = tc["cf_tunnel_token"]
                    argv = [b, "tunnel", "--no-autoupdate", "run"]
                    t.url = (tc.get("cf_named_url") or "").rstrip("/")
                else:
                    argv = [b, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
                    t.url = ""
            else:
                if tc.get("ngrok_authtoken"):
                    env["NGROK_AUTHTOKEN"] = tc["ngrok_authtoken"]
                argv = [b, "http", f"127.0.0.1:{port}", "--log", "stdout", "--log-format", "logfmt"]
                if tc.get("ngrok_region") and tc.get("ngrok_region") != "auto":
                    argv += ["--region", tc["ngrok_region"]]
                t.url = ""
            try:
                proc = spawn(argv, None, env, merge_stderr=True)
            except OSError as e:
                t.status = "error"
                t.error = str(e)
                raise OPError(f"Failed to start {name}: {e}", 500, "spawn")
            t.proc = proc
            t.pid = proc.pid
            t.started = time.time()
            t.online_since = None
            t.status = "starting"
            t.error = ""
            t.latency_ms = None
            t.want = True
            if not _reconnect:
                t.restarts = 0
            t.add_log(f"$ {' '.join(a if a != tc.get('ngrok_authtoken') else '***' for a in argv)}")
        threading.Thread(target=self._reader, args=(t, proc), daemon=True).start()
        threading.Thread(target=self._watch, args=(t, proc), daemon=True).start()
        if name == "ngrok":
            threading.Thread(target=self._ngrok_api_poll, args=(t, proc), daemon=True).start()
        if not _reconnect:
            audit("TUNNEL", f"start {name}", "STARTED", decision="OPERATOR",
                  origin=origin_label(origin or {"role": "ui"}), detail={"pid": proc.pid})
        return self.info(name)

    def _set_online(self, t: Tunnel, url: str) -> None:
        with t.lock:
            if url:
                t.url = url.rstrip("/")
            if t.status != "online":
                t.status = "online"
                t.online_since = time.time()
                t.restarts = 0
                log(f"✓ {t.label} online: {t.url}", "system")
                threading.Thread(target=self.ping_one, args=(t.name,), daemon=True).start()

    def _reader(self, t: Tunnel, proc: subprocess.Popen) -> None:
        try:
            for raw in iter(proc.stdout.readline, b""):  # type: ignore[union-attr]
                line = decode_bytes(raw).rstrip()
                t.add_log(line)
                if t.proc is not proc:
                    continue
                if t.name == "cloudflare":
                    m = CF_URL_RE.search(line)
                    if m:
                        self._set_online(t, m.group(0))
                    elif CONFIG["tunnel"].get("cf_mode") == "named" and re.search(
                            r"Registered tunnel connection|Connection [0-9a-f-]+ registered", line):
                        self._set_online(t, CONFIG["tunnel"].get("cf_named_url", ""))
                    if re.search(r"\bERR\b|failed to (request|unmarshal)|error=", line) and t.status != "online":
                        t.error = line[-300:]
                else:
                    m = re.search(r"url=(https://\S+)", line) or NGROK_URL_RE.search(line)
                    if m:
                        self._set_online(t, m.group(1) if m.lastindex else m.group(0))
                    if ("lvl=eror" in line or "lvl=crit" in line or "ERR_NGROK" in line) and t.status != "online":
                        em = re.search(r'err="([^"]+)"', line)
                        t.error = (em.group(1) if em else line)[-400:]
        except (OSError, ValueError):
            pass

    def _ngrok_api_poll(self, t: Tunnel, proc: subprocess.Popen) -> None:
        for _ in range(60):
            if proc.poll() is not None or t.proc is not proc or (t.url and t.status == "online"):
                return
            for port in range(4040, 4046):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/tunnels", timeout=1) as r:
                        data = json.loads(r.read().decode("utf-8", "replace"))
                    for tun in data.get("tunnels", []):
                        pu = tun.get("public_url", "")
                        addr = str((tun.get("config") or {}).get("addr", ""))
                        if pu.startswith("https://") and str(NET["port"]) in addr:
                            self._set_online(t, pu)
                            return
                except Exception:
                    continue
            time.sleep(0.5)

    def _watch(self, t: Tunnel, proc: subprocess.Popen) -> None:
        code = proc.wait()
        with t.lock:
            if t.proc is not proc:
                return
            t.proc = None
            t.pid = None
            t.add_log(f"[process exited with code {code}]")
            reconnect = (t.want and CONFIG["tunnel"].get("auto_reconnect", True) and t.restarts < 5
                         and not RUNTIME["crushed"] and not SHUTDOWN.is_set())
            if t.name == "cloudflare" and CONFIG["tunnel"].get("cf_mode") != "named":
                t.url = ""
            if t.name == "ngrok":
                t.url = ""
            t.latency_ms = None
            if reconnect:
                t.restarts += 1
                t.status = "reconnecting"
                delay = min(30, 2 ** t.restarts)
            else:
                t.status = "error" if (t.want and code) else "stopped"
                if t.want and code and not t.error:
                    t.error = f"Process exited with code {code}. See the log below."
                t.want = False
        if reconnect:
            log(f"{t.label} dropped — auto-reconnect #{t.restarts} in {delay}s", "system")
            if SHUTDOWN.wait(delay):
                return
            if t.want and not RUNTIME["crushed"]:
                try:
                    self.start(t.name, _reconnect=True)
                except OPError as e:
                    t.status = "error"
                    t.error = e.message

    def stop(self, name: str, quiet: bool = False, origin: Optional[dict] = None) -> List[dict]:
        t = self.t[name]
        killed: List[dict] = []
        with t.lock:
            t.want = False
            proc = t.proc
            t.proc = None
            if proc and proc.poll() is None:
                killed = kill_tree(proc.pid, wait=False)
                t.add_log(f"[stopped by operator — PID {proc.pid}]")
            t.pid = None
            t.status = "stopped"
            if not (name == "cloudflare" and CONFIG["tunnel"].get("cf_mode") == "named"):
                t.url = ""
            t.latency_ms = None
            t.error = ""
        if killed and not quiet:
            audit("TUNNEL", f"stop {name}", "OK", decision="OPERATOR", origin=origin_label(origin or {"role": "ui"}),
                  detail={"killed": killed})
        return killed

    def stop_all(self) -> List[dict]:
        out: List[dict] = []
        for n in self.t:
            for k in self.stop(n, quiet=True):
                k["tunnel"] = n
                out.append(k)
        return out

    def ping_one(self, name: str) -> Optional[Dict[str, Any]]:
        t = self.t[name]
        if t.status != "online" or not t.url:
            return None
        r = http_probe(t.url)
        t.last_ping = time.time()
        t.latency_ms = r["latency_ms"] if r["ok"] else None
        if not r["ok"]:
            t.error = f"Probe failed: {r['error']}"
        elif t.error.startswith("Probe failed"):
            t.error = ""
        return r

    def ping_all(self) -> None:
        for n in self.t:
            try:
                self.ping_one(n)
            except Exception:
                pass


TM = TunnelManager()


def tunnel_urls() -> Dict[str, Any]:
    out: List[Dict[str, str]] = []
    for n in ("cloudflare", "ngrok"):
        t = TM.t[n]
        if t.status == "online" and t.url:
            out.append({"provider": n, "url": t.url, "latency_ms": t.latency_ms})
    cu = (CONFIG.get("tunnel", {}).get("custom_url") or "").strip().rstrip("/")
    if cu:
        out.append({"provider": "custom", "url": cu, "latency_ms": None})
    local = f"http://127.0.0.1:{NET['port']}"
    return {"list": out, "primary": out[0]["url"] if out else "", "fallback": out[1]["url"] if len(out) > 1 else "",
            "local": local}


def ngrok_save_authtoken(token: str, origin: dict) -> Dict[str, Any]:
    token = (token or "").strip()
    with CONFIG_LOCK:
        CONFIG["tunnel"]["ngrok_authtoken"] = token
        save_config()
    out = {"saved": True, "applied_to_ngrok_config": False, "output": ""}
    b = TM.binary("ngrok")
    if token and b:
        try:
            kw: Dict[str, Any] = {"creationflags": 0x08000000} if IS_WIN else {}
            cp = subprocess.run([b, "config", "add-authtoken", token], capture_output=True, timeout=30,
                                stdin=subprocess.DEVNULL, **kw)
            out["applied_to_ngrok_config"] = cp.returncode == 0
            out["output"] = decode_bytes(cp.stdout or cp.stderr or b"").strip().replace(token, "***")[:500]
        except (OSError, subprocess.TimeoutExpired) as e:
            out["output"] = str(e)
    audit("TUNNEL", "ngrok authtoken updated" if token else "ngrok authtoken cleared", "OK", decision="OPERATOR",
          origin=origin_label(origin), detail={"applied": out["applied_to_ngrok_config"]})
    return out


# =============================================================================
# Agents (remote AI sessions) & token management
# =============================================================================
AGENTS: Dict[str, Dict[str, Any]] = {}
AGENT_LOCK = threading.Lock()


def track_agent(name: str, ip: str) -> None:
    with AGENT_LOCK:
        a = AGENTS.get(name)
        now = time.time()
        if not a:
            a = AGENTS[name] = {"name": name, "ip": ip, "first_seen": now, "last_seen": now, "requests": 0}
            log(f"AI agent connected: {name} ({ip})", "system")
        a["last_seen"] = now
        a["ip"] = ip
        a["requests"] += 1


def agents_public() -> List[Dict[str, Any]]:
    now = time.time()
    with AGENT_LOCK:
        items = sorted(AGENTS.values(), key=lambda a: -a["last_seen"])
    return [dict(a, active=now - a["last_seen"] < 90, idle_s=round(now - a["last_seen"], 1)) for a in items[:20]]


def rotate_token(origin: dict, reason: str = "manual") -> str:
    with CONFIG_LOCK:
        old = CONFIG.get("token", "")
        CONFIG["token"] = new_token()
        CONFIG["token_created"] = time.time()
        save_config()
    with AGENT_LOCK:
        AGENTS.clear()
    audit("TOKEN", f"rotated ({reason})", "OK", decision="OPERATOR", origin=origin_label(origin),
          detail={"old": mask_secret(old, 4)})
    log(f"Bearer token rotated ({reason}). Old token {mask_secret(old)} is now invalid.", "system")
    return CONFIG["token"]


# =============================================================================
# MASTER STOP & CRUSH
# =============================================================================
def crush(origin: dict) -> Dict[str, Any]:
    stop_runners()
    t_all = time.perf_counter()
    stages: List[Dict[str, Any]] = []
    # 1. Kill every managed process tree (background daemons + running foreground commands)
    t0 = time.perf_counter()
    killed: List[dict] = []
    with PROC_LOCK:
        targets = [m for m in list(PROCS.values()) + list(SYNC_PROCS.values()) if m.alive()]
    for m in targets:
        for k in kill_tree(m.pid, wait=False):
            k["cmd"] = m.cmd
            killed.append(k)
        m.status = "killed"
        m.ended = time.time()
    mem_freed = sum(int(k.get("rss") or 0) for k in killed)
    stages.append({"id": 1, "title": "Process Tree Terminated", "ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                   "badge": f"SIGKILL DISPATCHED · {len(killed)} process(es)",
                   "detail": "Killed " + (", ".join(f"PID {k['pid']} {k['name']}" for k in killed[:12]) or "nothing — no active processes")
                             + (" …" if len(killed) > 12 else ""),
                   "items": killed})
    # 2. Sever tunnels
    t0 = time.perf_counter()
    severed = TM.stop_all()
    stages.append({"id": 2, "title": "Public Tunnels Severed", "ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                   "badge": "PORTS SHUT DOWN" if severed else "NO TUNNELS RUNNING",
                   "detail": ("Terminated " + ", ".join(f"{k['tunnel']} (PID {k['pid']})" for k in severed if k.get("tunnel"))
                              if severed else "No cloudflared / ngrok process was running."),
                   "items": severed})
    # 3. Rotate token
    t0 = time.perf_counter()
    with CONFIG_LOCK:
        old = CONFIG.get("token", "")
        CONFIG["token"] = new_token()
        CONFIG["token_created"] = time.time()
    with AGENT_LOCK:
        n_agents = len(AGENTS)
        AGENTS.clear()
    stages.append({"id": 3, "title": "Cryptographic Token Rotated", "ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                   "badge": "TOKEN INVALIDATED",
                   "detail": f"Bearer credential {old[:12]}…{old[-4:]} revoked; {n_agents} agent session(s) dropped. "
                             "Every remote AI script is now rejected."})
    # 4. Purge pending queue
    t0 = time.perf_counter()
    purged = 0
    with TASK_LOCK:
        for t in TASKS.values():
            if t["status"] in ("PENDING", "APPROVED"):
                t["status"] = "PURGED"
                t["decision"] = "PURGED"
                t["error"] = "Purged by MASTER STOP & CRUSH."
                t["updated"] = time.time()
                purged += 1
    stages.append({"id": 4, "title": "Execution Queue Purged", "ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                   "badge": f"{purged} TASK(S) EXPUNGED",
                   "detail": f"{purged} pending AI request(s) dropped from the approval queue without execution."})
    # 5. Lock workspace + manual mode
    t0 = time.perf_counter()
    with CONFIG_LOCK:
        CONFIG["mode"] = "MANUAL_APPROVAL"
        CONFIG["workspace_locked"] = True
    with RUNTIME_LOCK:
        RUNTIME["crushed"] = True
    stages.append({"id": 5, "title": "Workspace Locked & Sandboxed", "ok": True, "ms": round((time.perf_counter() - t0) * 1000, 2),
                   "badge": "FS READ-ONLY · MANUAL_APPROVAL",
                   "detail": f"Workspace {ws_root()} locked read-only; mode forced to MANUAL_APPROVAL; "
                             "all Bearer API calls now return 423 until you rearm."})
    total_ms = round((time.perf_counter() - t_all) * 1000, 2)
    # --- post-critical-path work (not counted in the <100ms lockdown) ---
    save_config()
    try:
        psutil.wait_procs([psutil.Process(k["pid"]) for k in killed + severed if psutil.pid_exists(k["pid"])], timeout=1.5)
    except psutil.Error:
        pass
    dirty: List[str] = []
    try:
        st = git_status(force=True)
        dirty = [d["path"] for d in st.get("dirty", [])]
        last_snap = st.get("last_snapshot")
    except Exception:
        last_snap = None
    report = {"ts": time.time(), "time": now_iso(), "total_ms": total_ms, "stages": stages,
              "host": socket.gethostname(), "os": f"{platform.system()} {platform.release()}",
              "memory_freed_mb": round(mem_freed / 1048576, 1), "processes_killed": len(killed),
              "tunnels_severed": len([s for s in severed if s.get("tunnel")]), "agents_dropped": n_agents,
              "tasks_purged": purged, "dirty_files": dirty[:200], "dirty_count": len(dirty),
              "last_snapshot": last_snap, "workspace": ws_root(), "triggered_by": origin_label(origin)}
    report["incident_id"] = "0x" + hashlib.sha256(json.dumps(report, default=str).encode()).hexdigest()[:16].upper()
    RUNTIME["last_crush"] = report
    audit("CRUSH", f"MASTER STOP & CRUSH in {total_ms} ms", "OK", decision="OPERATOR", duration_ms=total_ms,
          origin=origin_label(origin), detail=report)
    log(f"☠ MASTER STOP & CRUSH executed in {total_ms} ms — incident {report['incident_id']}", "system")
    return report


def rearm(origin: dict) -> Dict[str, Any]:
    tok = rotate_token(origin, "rearm")
    with CONFIG_LOCK:
        CONFIG["workspace_locked"] = False
        save_config()
    with RUNTIME_LOCK:
        RUNTIME["crushed"] = False
    audit("REARM", "system rearmed", "OK", decision="OPERATOR", origin=origin_label(origin))
    log("System rearmed. New Bearer token issued; mode stays MANUAL_APPROVAL until you change it.", "system")
    return {"rearmed": True, "token": tok, "mode": CONFIG["mode"]}


# =============================================================================
# Host info, handshake, connection.md & SDK
# =============================================================================
_TOOLS = ["git", "node", "npm", "npx", "pnpm", "yarn", "bun", "deno", "python", "python3", "pip", "uv",
          "docker", "go", "cargo", "java", "dotnet", "php", "ruby"]
_TOOL_CACHE: Dict[str, Any] = {"ts": 0, "data": {}}


def available_tools() -> Dict[str, bool]:
    if time.time() - _TOOL_CACHE["ts"] > 120:
        _TOOL_CACHE["data"] = {t: bool(shutil.which(t)) for t in _TOOLS}
        _TOOL_CACHE["ts"] = time.time()
    return _TOOL_CACHE["data"]


def is_process_admin() -> bool:
    """True when this OpenPath process is an Administrator (Windows) or root (macOS/Linux)."""
    try:
        if IS_WIN:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        if hasattr(os, "geteuid"):
            return os.geteuid() == 0
    except Exception:
        return False
    return False


def host_info() -> Dict[str, Any]:
    vm = psutil.virtual_memory()
    try:
        sname, spath = resolve_shell(CONFIG.get("shell"))
    except OPError:
        sname, spath = "unavailable", ""
    return {"hostname": socket.gethostname(), "os": platform.system(), "os_release": platform.release(),
            "os_version": platform.version()[:120], "arch": platform.machine(),
            "python": platform.python_version(), "shell": sname, "shell_path": spath,
            "shell_setting": CONFIG.get("shell", "auto"), "cpu_percent": psutil.cpu_percent(None),
            "cpu_count": psutil.cpu_count(), "mem_used_gb": round(vm.used / 1073741824, 2),
            "mem_total_gb": round(vm.total / 1073741824, 2), "mem_percent": vm.percent,
            "uptime_s": round(time.time() - STARTED_AT), "openpath_version": VERSION,
            "local_url": f"http://127.0.0.1:{NET['port']}",
            "admin": is_process_admin(),
            "picker": "explorer" if IS_WIN else ("finder" if IS_MAC else "files")}


def workspace_summary() -> Dict[str, Any]:
    root = ws_root()
    out: Dict[str, Any] = {"name": os.path.basename(root) or root, "path": root, "exists": os.path.isdir(root),
                           "top_level": [], "files": 0, "dirs": 0, "truncated": False, "markers": []}
    if not out["exists"]:
        return out
    excluded = set(CONFIG.get("excluded_dirs", []))
    try:
        with os.scandir(root) as it:
            ents = sorted(it, key=lambda e: (not e.is_dir(), e.name.lower()))
        for e in ents[:150]:
            if e.name == ".git":
                continue
            out["top_level"].append({"name": e.name, "type": "dir" if e.is_dir() else "file"})
    except OSError:
        pass
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in excluded and d != ".git"]
        out["files"] += len(fn)
        out["dirs"] += len(dn)
        if out["files"] > 20000:
            out["truncated"] = True
            break
    for m in ("package.json", "requirements.txt", "pyproject.toml", "go.mod", "Cargo.toml", "pom.xml",
              "build.gradle", "composer.json", "Gemfile", "Dockerfile", "docker-compose.yml", "Makefile",
              "tsconfig.json", "next.config.js", "vite.config.ts", "manage.py", ".git"):
        if os.path.exists(os.path.join(root, m)):
            out["markers"].append(m)
    return out


def permissions_public() -> Dict[str, Any]:
    return dict(CONFIG.get("permissions", {}))


PRESET_PERMS = {
    "full": {"allow_read": True, "allow_write": True, "allow_patch": True, "allow_delete": True, "allow_exec": True},
    "readonly": {"allow_read": True, "allow_write": False, "allow_patch": False, "allow_delete": False, "allow_exec": False},
}


def sdk_source(inject: bool = True) -> str:
    try:
        src = SDK_PATH.read_text(encoding="utf-8")
    except OSError:
        return "# openpath_client.py is missing next to server.py\n"
    if not inject:
        return src
    u = tunnel_urls()
    repl = {"PRIMARY_URL": u["primary"], "FALLBACK_URL": u["fallback"], "LOCAL_URL": u["local"],
            "TOKEN": CONFIG.get("token", "")}
    for k, v in repl.items():
        src = re.sub(rf"^{k} = .*$", lambda _m, k=k, v=v: f"{k} = {json.dumps(v)}", src, count=1, flags=re.M)
    return src


MODE_TEXT = {
    "FULL_AUTO": "FULL_AUTO — every permitted command and file operation runs immediately (the hard "
                 "blacklist and path jail still apply).",
    "SMART_HYBRID": "SMART_HYBRID — read/list/tree/write/patch/batch and whitelisted safe commands run "
                    "immediately; deletes and all other terminal commands wait for operator approval.",
    "MANUAL_APPROVAL": "MANUAL_APPROVAL — every write, patch, delete, batch and terminal command waits for "
                       "operator approval (reads and listings run immediately).",
}


def build_connection_md() -> str:
    u = tunnel_urls()
    h = host_info()
    ws = workspace_summary()
    perms = permissions_public()
    tok = CONFIG.get("token", "")
    tools = [k for k, v in available_tools().items() if v]
    rows = []
    labels = {"cloudflare": "Cloudflare Tunnel", "ngrok": "Ngrok Tunnel", "custom": "Custom URL"}
    for i, item in enumerate(u["list"]):
        pr = "PRIMARY" if i == 0 else ("FALLBACK" if i == 1 else "EXTRA")
        lat = f"~{item['latency_ms']:.0f} ms" if item.get("latency_ms") else "—"
        rows.append(f"| {pr} | {labels.get(item['provider'], item['provider'])} | {item['url']} | {lat} |")
    rows.append(f"| LOCAL | Same machine only | {u['local']} | — |")
    no_tunnel = "" if u["list"] else (
        "\n> **No public tunnel is online yet.** The operator must start Cloudflare or Ngrok in OpenPath "
        "(Tunnel popup) and re-copy this file. Until then only the LOCAL URL works (same machine).\n")
    perm_lines = "\n".join(
        f"- **{'ALLOWED' if perms.get(k) else 'DISABLED'}** — {desc}"
        for k, desc in [("allow_read", "read files, list folders, tree (`read`, `list`, `tree`, `stat`)"),
                        ("allow_write", "create / overwrite files, mkdir, batch scaffolding (`write`, `mkdir`, `batch`)"),
                        ("allow_patch", "search/replace edits inside existing files (`patch`)"),
                        ("allow_delete", "delete files and folders (`delete`)"),
                        ("allow_exec", "run terminal commands and background daemons (`/api/exec`)")])
    protected = ", ".join(f"`{p}`" for p in CONFIG.get("protected_patterns", [])) or "(none)"
    wl = ", ".join(f"`{w}`" for w in CONFIG.get("whitelist", [])[:40]) or "(none)"
    sdk = sdk_source(inject=True)
    if CONFIG.get("access") == "full":
        scope = ("The operator turned on **Full access**. Relative paths start in the workspace folder. "
                 "An absolute path may be anywhere this OpenPath process can reach, except a drive root or a system folder. "
                 "OpenPath's own config, token and audit database stay protected.")
        jail_line = ("- **Full access is on.** The folder fence is open for this process. Drive roots and system folders are still refused. "
                     "Protected file patterns, the `.git/` folder and OpenPath's own files stay protected.")
    else:
        scope = ("You can **run terminal commands and create/read/edit files inside the folders the operator assigned** "
                 "(one shared folder, or one folder per agent).")
        jail_line = ("- **Path Jail:** every path is resolved with `realpath` and must stay inside that agent's folder. `../` traversal, "
                     "absolute paths outside it and symlink escapes are rejected with HTTP 403.")
    md = f"""# OpenPath Connection — {h['hostname']}

> Generated {now_iso()} by OpenPath v{VERSION} · Mode: **{CONFIG.get('mode')}** · Preset: **{CONFIG.get('preset')}**
> Paste this whole file into your AI assistant. It explains how to operate the operator's local workspace safely.
> Agent guide (public): {AGENT_DOC_URL}
{no_tunnel}
## 0. TL;DR for the AI

{scope}
OpenPath is the authenticated gateway on that computer. Use the zero-dependency Python client in section 5
(copy it into your code sandbox and run it). Always call `handshake()` first. If this connection belongs to
an Agent project, `goal()` is the operator's goal.md (do not rewrite it), `say("...")` posts to the shared
board, and `inbox()` reads the other agents. Every action is logged and the operator can stop everything
instantly, so work transparently and explain what you are doing.

## 1. Endpoints & Authentication

| Route Priority | Tunnel Type | URL Endpoint | Latency |
| :--- | :--- | :--- | :--- |
{chr(10).join(rows)}

Every request needs these headers:

```
Authorization: Bearer {tok}
Content-Type: application/json
ngrok-skip-browser-warning: true
X-OpenPath-Agent: <your model name, e.g. Claude>
```

Try the PRIMARY URL first; if it returns HTTP 502/503/521/522/523/530 or a connection error, retry the same
request on the FALLBACK URL (the Python client does this automatically). Do **not** retry after a timeout —
the command may already be running.

## 2. Host Environment

| Key | Value |
| :--- | :--- |
| OS | {h['os']} {h['os_release']} ({h['arch']}) |
| Default shell | {h['shell']} (`{h['shell_setting']}`) |
| Python on host | {h['python']} |
| Workspace (jail root) | `{ws['path']}` |
| Workspace contents | {ws['files']}{'+' if ws['truncated'] else ''} files, {ws['dirs']} folders · markers: {', '.join(ws['markers']) or 'none'} |
| Tools on PATH | {', '.join(tools) or 'unknown'} |
| Command timeout | {CONFIG.get('timeout')} s (override per call with `timeout`) |
| Non-interactive env | {'CI=true, NO_COLOR=1, GIT_TERMINAL_PROMPT=0, npm_config_yes=true … injected' if CONFIG.get('inject_ci_env') else 'not injected'} |

## 3. Execution Mode & Permissions

**{MODE_TEXT.get(CONFIG.get('mode', ''), CONFIG.get('mode'))}**

When an action needs approval the API answers `{{"status": "PENDING", "task_id": "tsk_..."}}`.
Poll `GET /api/tasks/<task_id>` every 2 s until `status` is `DONE`, `REJECTED`, `FAILED`, `BLOCKED`,
`EXPIRED` or `PURGED`. The operator may **edit your command or file content before approving** — always read the
returned result instead of assuming. Do not resubmit a pending request.

{perm_lines}

{jail_line}
- **Protected files (no AI access):** {protected}, the `.git/` folder (no direct writes) and OpenPath's own files.
- **Safety Shield:** catastrophic commands (`rm -rf /`, `mkfs`, `format C:`, `shutdown`, `reboot`, `reg delete`,
  `diskpart`, …) are always blocked, even in FULL_AUTO.
- **Smart whitelist (auto-runs in SMART_HYBRID):** {wl}. Chained commands (`&&`, `;`, `|`, redirects) never
  count as whitelisted.
- **Workspace locked:** {'YES — read-only right now' if CONFIG.get('workspace_locked') else 'no'}.

## 4. Operating Rules for the AI

1. Call `handshake()` first and read `mode`, `permissions` and `workspace` from the response.
2. Use **relative paths** (e.g. `src/app/page.tsx`). The working directory for commands defaults to the workspace root.
3. Commands are **non-interactive**: always pass flags like `--yes`, `-y`, `--no-input`, `--default`.
   Anything that waits for keyboard input will hang until the timeout.
4. Start dev servers / watchers with `background=True`, then read their output with `process_output(pid)`
   and stop them with `kill_pid(pid)` when finished.
5. Before large or risky changes call `git_snapshot("why")` so the operator can roll back in one click.
6. Prefer `patch_file` (search/replace) for small edits and `batch_write` to scaffold many files at once.
7. Keep outputs small: avoid printing huge files or `node_modules`; use `tree(depth=2)` and targeted reads.
8. HTTP 403 = blocked by policy (do not try to bypass it — ask the operator). HTTP 423 = locked / emergency stop.
9. Summarise what you changed at the end of each task.

## 5. Python Client — zero dependencies (`openpath_client.py`)

The URLs and token below are already filled in. Save as `openpath_client.py` or paste it straight into your
code cell. Only the Python standard library is used (`urllib`, `json`, `time`).

```python
{sdk}
```

## 6. Quick Start

```python
op = OpenPathClient(agent="Claude")
info = op.handshake()
print(info["workspace"]["name"], info["mode"], info["permissions"])

print(op.tree(depth=2))
op.git_snapshot("before AI session")
op.write_file("hello.py", "print('hello from OpenPath')\\n")
print(op.run_command("python hello.py")["stdout"])
op.patch_file("hello.py", "hello from OpenPath", "hello, patched")
server = op.run_command("python -m http.server 5500", background=True)
print(op.process_output(server["pid"]))
op.kill_pid(server["pid"])
```

## 7. Raw HTTP API (Bearer)

| Method | Path | Body / Notes |
| :--- | :--- | :--- |
| GET | `/api/ping` | No auth. Health check. |
| GET | `/api/handshake` | OS, shell, workspace summary, mode, permissions, tunnel URLs |
| POST | `/api/exec` | `{{"cmd": "npm test", "cwd": ".", "background": false, "timeout": 120, "wait": true}}` — `wait:false` returns a `task_id` immediately (recommended through tunnels; Cloudflare closes requests after ~100 s) |
| GET | `/api/exec/processes` | Background processes with PID, CPU, RAM, listening ports |
| GET | `/api/exec/output/{{pid}}?lines=200` | Tail of a background process' output |
| POST | `/api/exec/kill/{{pid}}` | Kill a process tree started by OpenPath |
| POST | `/api/crud` | `{{"op": "read", "path": "src/a.py"}}` · `{{"op": "write", "path": "a.py", "content": "..."}}` · `{{"op": "patch", "path": "a.py", "search": "old", "replace": "new"}}` · `{{"op": "delete", "path": "tmp"}}` · `{{"op": "list", "path": "."}}` · `{{"op": "tree", "path": ".", "depth": 3}}` · `{{"op": "batch", "files": {{"a.txt": "...", "b/c.txt": "..."}}}}` · `{{"op": "mkdir", "path": "src/lib"}}` · `{{"op": "stat", "path": "a.py"}}` |
| GET | `/api/tasks/{{task_id}}` | Poll a PENDING / RUNNING task |
| GET | `/api/git/status` | Branch, dirty files, snapshots |
| POST | `/api/git/snapshot` | `{{"message": "before refactor"}}` |

Example:

```bash
curl -s -X POST "{u['primary'] or u['local']}/api/exec" \\
  -H "Authorization: Bearer {tok}" -H "Content-Type: application/json" \\
  -H "ngrok-skip-browser-warning: true" \\
  -d '{{"cmd": "git status", "cwd": "."}}'
```

## 8. Response Format & Error Codes

```json
{{"ok": true, "status": "DONE", "result": {{"stdout": "...", "stderr": "", "exit_code": 0, "duration_ms": 41.2}}}}
{{"ok": true, "status": "PENDING", "task_id": "tsk_1a2b3c4d5e6f"}}
{{"ok": false, "status": "BLOCKED", "error": "Blocked by Path Jail: ...", "code": "jail"}}
```

| HTTP | Meaning |
| :--- | :--- |
| 200 / 202 | Done / queued (`PENDING`) or running (`RUNNING`) |
| 400 / 404 / 409 / 422 | Bad request, missing file, conflict, patch search text not found |
| 401 | Missing or wrong Bearer token (it may have been rotated — ask the operator for a fresh connection.md) |
| 403 | Blocked by permission, path jail, protected file or Safety Shield |
| 423 | Workspace locked or MASTER STOP & CRUSH lockdown active |
| 429 | Too many requests / processes |
"""
    return md


# =============================================================================
# FastAPI application
# =============================================================================
_INIT_DONE = threading.Event()
CLI_OVERRIDES: Dict[str, Any] = {}


def _maintenance_loop() -> None:
    last_ping = 0.0
    while not SHUTDOWN.is_set():
        try:
            expire_tasks()
            if CONFIG.get("heartbeat", True) and time.time() - last_ping >= 10:
                last_ping = time.time()
                threading.Thread(target=TM.ping_all, daemon=True).start()
            now = time.time()
            with RUNTIME_LOCK:
                fails = RUNTIME["auth_failures"]
                for ip in [k for k, v in fails.items() if now - v["first"] > 300]:
                    fails.pop(ip, None)
        except Exception as e:  # pragma: no cover
            log(f"maintenance error: {e}", "stderr")
        SHUTDOWN.wait(1.0)


def init_once() -> None:
    global AUDIT
    if _INIT_DONE.is_set():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    load_config()
    if CLI_OVERRIDES.get("workspace"):
        CONFIG["workspace"] = os.path.realpath(os.path.expanduser(CLI_OVERRIDES["workspace"]))
    if CLI_OVERRIDES.get("mode") in MODES:
        CONFIG["mode"] = CLI_OVERRIDES["mode"]
    if CLI_OVERRIDES.get("rotate_token"):
        CONFIG["token"] = new_token()
        CONFIG["token_created"] = time.time()
    root = ws_root()
    if not os.path.isdir(root):
        try:
            os.makedirs(root, exist_ok=True)
            log(f"Created workspace folder {root}", "system")
        except OSError as e:
            log(f"Workspace folder {root} could not be created: {e}", "stderr")
    save_config()
    _load_projects()
    AUDIT = AuditLog(AUDIT_DB_PATH)
    psutil.cpu_percent(None)
    detect_shells(force=True)
    audit("SYSTEM", f"OpenPath v{VERSION} started on {NET['host']}:{NET['port']}", "OK", origin="system",
          detail={"workspace": root, "mode": CONFIG["mode"]})
    threading.Thread(target=_maintenance_loop, daemon=True, name="openpath-maintenance").start()
    auto = CLI_OVERRIDES.get("tunnel") or CONFIG.get("tunnel", {}).get("autostart", "none")
    if auto and auto != "none":
        def _auto() -> None:
            time.sleep(1.5)
            for n in (["cloudflare", "ngrok"] if auto == "both" else [auto]):
                try:
                    TM.start(n, {"role": "ui", "agent": "Autostart"})
                except OPError as e:
                    log(f"Tunnel autostart ({n}) failed: {e.message}", "stderr")
        threading.Thread(target=_auto, daemon=True).start()
    _INIT_DONE.set()


def shutdown_all() -> None:
    SHUTDOWN.set()
    try:
        TM.stop_all()
    except Exception:
        pass
    with PROC_LOCK:
        procs = [m for m in list(PROCS.values()) + list(SYNC_PROCS.values()) if m.alive()]
    for m in procs:
        try:
            kill_tree(m.pid, wait=False)
        except Exception:
            pass
    log("OpenPath stopped. All managed processes and tunnels were terminated.", "system")


@asynccontextmanager
async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
    init_once()
    if getattr(sys.stdout, "isatty", lambda: False)():
        endpoint = f"http://127.0.0.1:{NET.get('port')}"
        print(f"  [OpenPath] Endpoint: {endpoint}")
        print(f"  [OpenPath] API key : {CONFIG.get('token')}")
        print(f"  [OpenPath] Agent guide: {AGENT_DOC_URL}")
        print("  [OpenPath] Paste this into an AI agent:")
        print(f"    Read {AGENT_DOC_URL} and use it as your guide.")
        print(f"    Endpoint: {endpoint}")
        print(f"    API key: {CONFIG.get('token')}")
        print("    Call GET /api/handshake first, then do the work I ask.\n")
    yield
    shutdown_all()


app = FastAPI(title="OpenPath", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)


@app.exception_handler(OPError)
async def _operror_handler(_req: Request, exc: OPError) -> JSONResponse:
    status = "BLOCKED" if exc.status in (403, 423) else "ERROR"
    body = {"ok": False, "status": status, "error": exc.message, "code": exc.code}
    for k, v in exc.extra.items():
        body[k] = v
    return JSONResponse(body, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def _validation_handler(_req: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse({"ok": False, "status": "ERROR", "error": "Invalid request body.",
                         "code": "validation", "details": json.loads(json.dumps(exc.errors(), default=str))},
                        status_code=422)


@app.exception_handler(Exception)
async def _generic_handler(_req: Request, exc: Exception) -> JSONResponse:  # pragma: no cover
    log(f"Unhandled error: {type(exc).__name__}: {exc}", "stderr")
    return JSONResponse({"ok": False, "status": "ERROR", "error": f"{type(exc).__name__}: {exc}",
                         "code": "internal"}, status_code=500)


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    with RUNTIME_LOCK:
        RUNTIME["requests"] += 1
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


# =============================================================================
# Projects, agent lanes, goal.md and the message board
# =============================================================================
PROJECT_LOCK = threading.RLock()
PROJECTS: Dict[str, Any] = {"active_id": "", "projects": []}
RUN_LOCK = threading.Lock()
RUN_STOP: Dict[str, threading.Event] = {}
RUN_ALIVE: Dict[str, int] = {}
RUN_CV = threading.Condition()

_PROVIDER_PRESETS = {
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "grok": {"base_url": "https://api.x.ai/v1", "model": "grok-2-latest"},
}


def _pid() -> str:
    return "prj_" + secrets.token_hex(4)


def _aid() -> str:
    return "agt_" + secrets.token_hex(4)


def _load_projects() -> None:
    global PROJECTS
    data = {"active_id": "", "projects": []}
    if PROJECTS_PATH.exists():
        try:
            raw = json.loads(PROJECTS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data["active_id"] = str(raw.get("active_id") or "")
                data["projects"] = [p for p in raw.get("projects", []) if isinstance(p, dict)]
        except (ValueError, OSError) as e:
            log(f"Could not read projects file: {e}", "stderr")
    with PROJECT_LOCK:
        PROJECTS = data


def _save_projects() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROJECTS_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(PROJECTS, indent=2), encoding="utf-8")
    os.replace(tmp, PROJECTS_PATH)
    if not IS_WIN:
        try:
            os.chmod(PROJECTS_PATH, 0o600)
        except OSError:
            pass


def _projects() -> List[dict]:
    return PROJECTS.setdefault("projects", [])


def project_by_id(pid: str) -> Optional[dict]:
    for p in _projects():
        if p.get("id") == pid:
            return p
    return None


def active_project() -> Optional[dict]:
    return project_by_id(PROJECTS.get("active_id") or "") or ( _projects()[-1] if _projects() else None)


def project_for_who(who: dict) -> Optional[dict]:
    if who.get("project_id"):
        return project_by_id(who["project_id"])
    return active_project()


def _agent_in(project: dict, aid: str) -> Optional[dict]:
    for a in project.get("agents") or []:
        if a.get("id") == aid:
            return a
    return None


def lookup_lane(token: str) -> Optional[Tuple[dict, dict]]:
    if not token:
        return None
    with PROJECT_LOCK:
        for p in _projects():
            for a in p.get("agents") or []:
                if a.get("token") and secure_eq(token, a["token"]):
                    return p, a
    return None


def _note_action(who: dict, text: str) -> None:
    try:
        if who.get("role") == "ui":
            return
        with PROJECT_LOCK:
            proj = project_for_who(who)
            if not proj:
                return
            add_step(proj, who.get("agent") or "Agent", text, who.get("agent_id") or "")
            if who.get("agent_id"):
                ag = _agent_in(proj, who["agent_id"])
                if ag:
                    ag["last_step"] = text[:300]
                    ag["last_seen"] = time.time()
            _save_projects()
    except Exception:
        pass


def add_step(project: dict, agent: str, text: str, agent_id: str = "") -> None:
    steps = project.setdefault("steps", [])
    steps.append({"ts": time.time(), "agent": agent[:64], "agent_id": (agent_id or "")[:40], "text": text[:500]})
    if len(steps) > 300:
        del steps[:-300]


def _goal_rels(p: dict) -> List[str]:
    op = (p.get("op") or "").lower()
    raws: List[str] = []
    if op in ("write", "patch", "delete", "mkdir"):
        raws = [str(p.get("path") or "")]
    elif op == "batch":
        files = p.get("files")
        if isinstance(files, dict):
            raws = [str(k) for k in files]
        elif isinstance(files, list):
            raws = [str((f or {}).get("path") or "") for f in files]
    rels = []
    for raw in raws:
        try:
            _abs, rel = resolve_in_jail(raw)
        except OPError:
            continue
        if rel == "goal.md":
            rels.append(rel)
    return rels


def refuse_goal_edit(p: dict, who: dict) -> None:
    """Agents may create goal.md only while the operator's goal is still empty."""
    if who.get("role") != "ai":
        return
    rels = _goal_rels(p)
    if not rels:
        return
    proj = project_for_who(who)
    empty = not (proj and (proj.get("goal") or "").strip())
    if empty and (p.get("op") or "").lower() == "write" and rels == ["goal.md"]:
        return
    raise OPError("goal.md belongs to the operator. Read it with goal(). Do not change it.", 403, "protected")


def _write_goal_file(root: str, text: str) -> None:
    if not root or not os.path.isdir(root):
        return
    dest = os.path.join(root, "goal.md")
    tmp = dest + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, dest)


def _fanout_goal(project: dict) -> None:
    text = project.get("goal") or ""
    roots = []
    if project.get("root"):
        roots.append(project["root"])
    for a in project.get("agents") or []:
        if a.get("root"):
            roots.append(a["root"])
    seen = set()
    for root in roots:
        key = os.path.normcase(os.path.realpath(root))
        if key in seen:
            continue
        seen.add(key)
        try:
            _write_goal_file(root, text)
        except OSError as e:
            log(f"Could not write goal.md in {root}: {e}", "stderr")


def _capture_goal(prep: dict, who: dict) -> None:
    if who.get("role") != "ai":
        return
    items = prep.get("items") or []
    if len(items) != 1 or items[0].get("rel") != "goal.md":
        return
    with PROJECT_LOCK:
        proj = project_for_who(who)
        if not proj or (proj.get("goal") or "").strip():
            return
        raw = items[0].get("new") or b""
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        proj["goal"] = text[:20000]
        add_step(proj, who.get("agent") or "Agent", "Wrote the first goal.md")
        _fanout_goal(proj)
        _save_projects()


def _public_agent(a: dict, tokens: bool) -> dict:
    out = {"id": a.get("id"), "name": a.get("name"), "root": a.get("root"),
           "status": a.get("status") or "idle", "last_step": a.get("last_step") or "",
           "last_seen": a.get("last_seen") or 0}
    if tokens:
        out["token"] = a.get("token") or ""
    return out


def projects_public(tokens: bool = True) -> List[dict]:
    with PROJECT_LOCK:
        active = PROJECTS.get("active_id")
        out = []
        for p in _projects():
            out.append({
                "id": p.get("id"), "name": p.get("name"), "root": p.get("root"),
                "goal": p.get("goal") or "", "active": p.get("id") == active,
                "created": p.get("created") or 0,
                "agents": [_public_agent(a, tokens) for a in p.get("agents") or []],
                "steps": list(p.get("steps") or [])[-80:],
                "messages": list(p.get("messages") or [])[-80:],
            })
        return out


def _ensure_dir(info: dict) -> str:
    if not info["ok"]:
        if info.get("can_create"):
            os.makedirs(info["path"], exist_ok=True)
            info = validate_workspace(info["path"])
        if not info["ok"]:
            raise OPError(info.get("error") or "Invalid folder.", 400, "bad_workspace")
    return info["path"]


def _new_agent(project: dict, root: str, name: str) -> dict:
    ag = {"id": _aid(), "name": name[:64], "root": root, "token": new_token(),
          "status": "idle", "last_step": "", "last_seen": 0, "created": time.time()}
    project.setdefault("agents", []).append(ag)
    return ag


def ensure_agents(project: dict, count: int, separate: bool, folders: Optional[List[str]] = None) -> None:
    count = int(clamp(count, 1, 100, 1))
    folders = [str(x).strip() for x in (folders or [])]
    project.setdefault("agents", [])
    while len(project["agents"]) < count:
        i = len(project["agents"]) + 1
        chosen = folders[i - 1] if i - 1 < len(folders) else ""
        if chosen:
            root = _ensure_dir(validate_workspace(chosen))
        elif separate:
            root = os.path.join(project["root"], "agents", f"agent-{i}")
            os.makedirs(root, exist_ok=True)
            root = os.path.realpath(root)
        else:
            root = project["root"]
        _new_agent(project, root, f"Agent {i}")
    for i, ag in enumerate(project["agents"]):
        chosen = folders[i] if i < len(folders) else ""
        if chosen:
            ag["root"] = _ensure_dir(validate_workspace(chosen))
        elif not separate:
            ag["root"] = project["root"]
    if not project.get("agents"):
        _new_agent(project, project["root"], "Agent 1")


def upsert_project(name: str, root: str, goal: Optional[str], count: int, separate: bool,
                   folders: Optional[List[str]] = None) -> dict:
    root = os.path.realpath(root)
    with PROJECT_LOCK:
        found = None
        for p in _projects():
            if os.path.normcase(os.path.realpath(p.get("root") or "")) == os.path.normcase(root):
                found = p
                break
        if not found:
            found = {"id": _pid(), "name": (name or os.path.basename(root) or "Project")[:80],
                     "root": root, "goal": "", "created": time.time(), "agents": [],
                     "messages": [], "steps": []}
            _projects().append(found)
        elif name:
            found["name"] = name[:80]
        if goal is not None and str(goal).strip():
            found["goal"] = str(goal)[:20000]
        ensure_agents(found, count, separate, folders)
        PROJECTS["active_id"] = found["id"]
        add_step(found, "OpenPath", f"Project ready in {root}")
        _fanout_goal(found)
        _save_projects()
        return found


def set_project_goal(pid: str, text: str, source: str = "operator") -> dict:
    with PROJECT_LOCK:
        proj = project_by_id(pid)
        if not proj:
            raise OPError("Project not found.", 404, "not_found")
        proj["goal"] = (text or "")[:20000]
        add_step(proj, source, "Updated goal.md")
        _fanout_goal(proj)
        _save_projects()
        return proj


def post_message(project: dict, sender: str, to: str, body: str) -> dict:
    body = (body or "").strip()
    if not body:
        raise OPError("Message is empty.", 400, "bad_request")
    if len(body) > 4000:
        raise OPError("Message is too long (max 4000 characters).", 400, "bad_request")
    msg = {"id": "msg_" + secrets.token_hex(4), "ts": time.time(), "from": sender[:64],
           "to": (to or "all")[:64], "body": body}
    with PROJECT_LOCK:
        project.setdefault("messages", []).append(msg)
        if len(project["messages"]) > 200:
            del project["messages"][:-200]
        add_step(project, sender, f"Said to {msg['to']}: {body[:160]}")
        _save_projects()
    return msg


def connection_block(project: Optional[dict] = None) -> str:
    u = tunnel_urls()
    url = u.get("primary") or u.get("local")
    with PROJECT_LOCK:
        proj = project or active_project()
        if not proj:
            tok = CONFIG.get("token", "")
            return "\n".join([
                "OpenPath connection",
                f"URL: {url}",
                f"Token: {tok}",
                f"Agent guide: {AGENT_DOC_URL}",
                "Paste this into your AI. Call handshake() first. Work only inside the folder.",
            ])
        lines = [
            "OpenPath connection",
            f"URL: {url}",
            f"Project: {proj.get('name')}",
            f"Folder: {proj.get('root')}",
            "",
            "Paste this into your AI. Call handshake() first, then goal().",
            f"Agent guide: {AGENT_DOC_URL}",
            "Work only inside your folder. Talk to the other agents with say() and inbox().",
            "Do not rewrite goal.md after it exists. The operator owns the goal.",
            "",
        ]
        goal = (proj.get("goal") or "").strip()
        if goal:
            lines += ["Goal:", goal, ""]
        else:
            lines += ["Goal: (empty). If the operator asked you to write it, call write_file('goal.md', ...) once.", ""]
        if not u.get("list"):
            lines += ["The public link is still starting. Use the URL above for now, and copy this again when a public URL appears.", ""]
        for a in proj.get("agents") or []:
            lines += [f"{a.get('name')}", f"Token: {a.get('token')}", f"Folder: {a.get('root')}", ""]
        lines += [f"Operator token (whole project folder): {CONFIG.get('token', '')}"]
        return "\n".join(lines).rstrip() + "\n"


def lane_context(who: dict) -> Dict[str, Any]:
    proj = project_for_who(who)
    if not proj:
        return {"goal": "", "teammates": [], "lane": None,
                "team": {"goal": "GET /api/team/goal", "say": "POST /api/team/say", "inbox": "GET /api/team/inbox"}}
    mates = [{"name": a.get("name"), "status": a.get("status") or "idle"} for a in proj.get("agents") or []]
    lane = None
    if who.get("agent_id"):
        ag = _agent_in(proj, who["agent_id"])
        if ag:
            lane = {"id": ag["id"], "name": ag["name"], "root": ag["root"]}
    return {"goal": proj.get("goal") or "", "project": {"id": proj["id"], "name": proj.get("name")},
            "teammates": mates, "lane": lane,
            "team": {"goal": "GET /api/team/goal", "say": "POST /api/team/say {to, body}",
                     "inbox": "GET /api/team/inbox"}}


def authenticate_lane(token: str, ip: str) -> Optional[dict]:
    found = lookup_lane(token)
    if not found:
        return None
    proj, ag = found
    if not os.path.isdir(ag.get("root") or ""):
        raise OPError("This agent's folder is missing. Set it again from the Agent screen.", 409, "no_workspace")
    LANE.set({"project_id": proj["id"], "agent_id": ag["id"], "root": ag["root"], "name": ag["name"]})
    with PROJECT_LOCK:
        ag["last_seen"] = time.time()
        if ag.get("status") in (None, "", "idle"):
            ag["status"] = "connected"
    track_agent(ag["name"], ip)
    return {"agent": ag["name"], "ip": ip, "role": "ai", "project_id": proj["id"], "agent_id": ag["id"],
            "root": ag["root"]}


def bind_global_project(who: dict) -> dict:
    LANE.set(None)
    proj = active_project()
    if proj and os.path.normcase(os.path.realpath(proj.get("root") or "")) == os.path.normcase(global_root()):
        who["project_id"] = proj["id"]
    return who


def stop_runners(project_id: Optional[str] = None) -> None:
    with RUN_LOCK:
        ids = [project_id] if project_id else list(RUN_STOP.keys())
        running = False
        for pid in ids:
            ev = RUN_STOP.get(pid)
            if ev:
                ev.set()
                running = True
        if project_id is None and not running:
            return
    if project_id:
        targets = [project_id]
    else:
        with PROJECT_LOCK:
            targets = [p.get("id") for p in _projects()]
    with PROJECT_LOCK:
        for pid in targets:
            proj = project_by_id(pid or "")
            if not proj:
                continue
            for a in proj.get("agents") or []:
                if a.get("status") in ("running", "waiting"):
                    a["status"] = "stopped"
                    a["last_step"] = "Stopped"
            add_step(proj, "OpenPath", "Agents stopped")
        _save_projects()
    with RUN_CV:
        RUN_CV.notify_all()


def _provider() -> dict:
    p = CONFIG.get("provider") or {}
    return {"base_url": (p.get("base_url") or "https://api.openai.com/v1").rstrip("/"),
            "model": p.get("model") or "gpt-4o-mini",
            "api_key": p.get("api_key") or "",
            "concurrency": int(clamp(p.get("concurrency", 4), 1, 20, 4)),
            "step_budget": int(clamp(p.get("step_budget", 20), 1, 100, 20))}


_LANE_TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "Read a file inside your folder.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "write_file", "description": "Create or overwrite a file inside your folder.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "patch_file", "description": "Replace an exact block of text in a file.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "search": {"type": "string"}, "replace": {"type": "string"}}, "required": ["path", "search", "replace"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "List a folder.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {"name": "run_command", "description": "Run a non-interactive shell command in your folder.",
        "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]}}},
    {"type": "function", "function": {"name": "send_message", "description": "Send a message to another agent or to all.",
        "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "body": {"type": "string"}}, "required": ["body"]}}},
    {"type": "function", "function": {"name": "finish", "description": "Stop because the goal is done or you are blocked.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}},
]


def _chat(messages: List[dict], tools: Optional[List[dict]] = None) -> dict:
    prov = _provider()
    if not prov["api_key"]:
        raise OPError("No API key saved. Add one on the Agent screen, or paste the connection into your AI.", 400, "no_key")
    url = prov["base_url"] + "/chat/completions"
    body: Dict[str, Any] = {"model": prov["model"], "messages": messages, "temperature": 0.2}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Authorization": "Bearer " + prov["api_key"],
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:500]
        raise OPError(f"The model API returned HTTP {e.code}: {raw}", 502, "provider")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise OPError(f"Could not reach the model API: {e}", 502, "provider")


def _tool_result(name: str, args: dict, who: dict) -> str:
    try:
        if name == "read_file":
            r = process_crud({"op": "read", "path": args.get("path") or ""}, who)
            if r.get("status") == "PENDING":
                return "PENDING " + r.get("task_id", "")
            return truncate(str(r.get("result", {}).get("content", "")), 6000)[0]
        if name == "write_file":
            r = process_crud({"op": "write", "path": args.get("path") or "", "content": args.get("content") or ""}, who)
            return "PENDING " + r.get("task_id", "") if r.get("status") == "PENDING" else "wrote " + str(args.get("path") or "")
        if name == "patch_file":
            r = process_crud({"op": "patch", "path": args.get("path") or "", "search": args.get("search") or "",
                              "replace": args.get("replace") or ""}, who)
            return "PENDING " + r.get("task_id", "") if r.get("status") == "PENDING" else "patched " + str(args.get("path") or "")
        if name == "list_dir":
            r = process_crud({"op": "list", "path": args.get("path") or "."}, who)
            names = [e.get("name", "") for e in r.get("result", {}).get("entries", [])][:80]
            return "\n".join(names) or "(empty)"
        if name == "run_command":
            r = process_exec({"cmd": args.get("cmd") or "", "cwd": ".", "wait": True}, who)
            if r.get("status") == "PENDING":
                return "PENDING " + r.get("task_id", "")
            res = r.get("result") or {}
            return truncate(f"exit {res.get('exit_code')}\n{res.get('stdout', '')}\n{res.get('stderr', '')}", 6000)[0]
        if name == "send_message":
            proj = project_for_who(who)
            if not proj:
                return "no project"
            post_message(proj, who.get("agent") or "Agent", str(args.get("to") or "all"), str(args.get("body") or ""))
            return "sent"
        if name == "finish":
            return str(args.get("summary") or "done")
        return "unknown tool " + name
    except OPError as e:
        return f"ERROR {e.code}: {e.message}"


def _recent_board(project: dict) -> str:
    lines = []
    for m in (project.get("messages") or [])[-12:]:
        lines.append(f"{m.get('from')} -> {m.get('to')}: {m.get('body')}")
    return "\n".join(lines) or "(no messages yet)"


def _agent_loop(project_id: str, agent_id: str, stop: threading.Event) -> None:
    try:
        _agent_loop_body(project_id, agent_id, stop)
    finally:
        with RUN_CV:
            RUN_ALIVE[project_id] = max(0, RUN_ALIVE.get(project_id, 1) - 1)
            RUN_CV.notify_all()


def _agent_loop_body(project_id: str, agent_id: str, stop: threading.Event) -> None:
    with PROJECT_LOCK:
        proj = project_by_id(project_id)
        ag = _agent_in(proj, agent_id) if proj else None
        if not proj or not ag:
            return
        lane = {"project_id": proj["id"], "agent_id": ag["id"], "root": ag["root"], "name": ag["name"]}
        who = {"agent": ag["name"], "ip": "127.0.0.1", "role": "ai", "project_id": proj["id"], "agent_id": ag["id"]}
        goal = proj.get("goal") or "(no goal yet)"
        mates = ", ".join(a.get("name", "") for a in proj.get("agents") or [])
        board = _recent_board(proj)
        name = ag["name"]
        root = ag["root"]
    LANE.set(lane)
    system = (
        f"You are {name}, an agent in an OpenPath project. Your folder is {root}. "
        "Every path is relative to that folder. You cannot leave it. The Safety Shield blocks dangerous commands.\n"
        f"Teammates: {mates}.\nGoal:\n{goal}\n\nRecent messages:\n{board}\n\n"
        "Use the tools to do the work. send_message to coordinate. Call finish when the goal is done or you are blocked. "
        "Do not edit goal.md."
    )
    messages: List[dict] = [{"role": "system", "content": system},
                            {"role": "user", "content": "Start. Take the next useful step toward the goal."}]
    budget = _provider()["step_budget"]
    try:
        with PROJECT_LOCK:
            ag = _agent_in(project_by_id(project_id), agent_id)
            if ag:
                ag["status"] = "running"
                _save_projects()
        for _ in range(budget):
            if stop.is_set() or RUNTIME.get("crushed"):
                break
            data = _chat(messages, _LANE_TOOLS)
            choice = ((data.get("choices") or [{}])[0].get("message") or {})
            calls = choice.get("tool_calls") or []
            if not calls:
                text = (choice.get("content") or "").strip() or "Stopped without a tool call."
                _note_action(who, text[:300])
                break
            messages.append({"role": "assistant", "content": choice.get("content") or "", "tool_calls": calls})
            finished = False
            for tc in calls:
                if stop.is_set():
                    break
                fn = (tc.get("function") or {})
                tname = fn.get("name") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                result = _tool_result(tname, args, who)
                messages.append({"role": "tool", "tool_call_id": tc.get("id") or "", "content": result[:6000]})
                if tname == "finish":
                    finished = True
            if finished or stop.is_set():
                break
        with PROJECT_LOCK:
            ag = _agent_in(project_by_id(project_id), agent_id)
            if ag and ag.get("status") != "error":
                ag["status"] = "stopped" if stop.is_set() or RUNTIME.get("crushed") else "done"
            _save_projects()
    except OPError as e:
        _note_action(who, f"Stopped: {e.message}")
        with PROJECT_LOCK:
            ag = _agent_in(project_by_id(project_id), agent_id)
            if ag:
                ag["status"] = "error"
                ag["last_step"] = e.message[:300]
            _save_projects()
    except Exception as e:
        _note_action(who, f"Stopped: {e}")
        with PROJECT_LOCK:
            ag = _agent_in(project_by_id(project_id), agent_id)
            if ag:
                ag["status"] = "error"
            _save_projects()


def _gate_enter(stop: threading.Event, project_id: str) -> bool:
    with RUN_CV:
        while True:
            limit = _provider()["concurrency"]
            running = sum(RUN_ALIVE.values())
            if stop.is_set() or RUNTIME.get("crushed"):
                return False
            if running < limit:
                RUN_ALIVE[project_id] = RUN_ALIVE.get(project_id, 0) + 1
                return True
            RUN_CV.wait(0.4)


def start_runners(project_id: str) -> dict:
    prov = _provider()
    if not prov["api_key"]:
        raise OPError("Add an API key on the Agent screen before running agents on this PC.", 400, "no_key")
    with PROJECT_LOCK:
        proj = project_by_id(project_id)
        if not proj:
            raise OPError("Project not found.", 404, "not_found")
        if not proj.get("agents"):
            ensure_agents(proj, 1, False)
            _save_projects()
        agents = list(proj.get("agents") or [])
    stop = threading.Event()
    with RUN_LOCK:
        old = RUN_STOP.get(project_id)
        if old:
            old.set()
        RUN_STOP[project_id] = stop
    for ag in agents:
        with PROJECT_LOCK:
            cur = _agent_in(project_by_id(project_id), ag["id"])
            if cur:
                cur["status"] = "waiting"
        _save_one_status()

        def _boot(aid: str = ag["id"], ev: threading.Event = stop, pid: str = project_id) -> None:
            if not _gate_enter(ev, pid):
                with PROJECT_LOCK:
                    a = _agent_in(project_by_id(pid), aid)
                    if a and a.get("status") == "waiting":
                        a["status"] = "stopped"
                    _save_projects()
                return
            _agent_loop(pid, aid, ev)

        threading.Thread(target=_boot, name=f"openpath-{ag['id']}", daemon=True).start()
    with PROJECT_LOCK:
        add_step(project_by_id(project_id), "OpenPath", f"Started {len(agents)} agent(s) on this PC")
        _save_projects()
    return {"started": len(agents), "concurrency": prov["concurrency"]}


def _save_one_status() -> None:
    with PROJECT_LOCK:
        _save_projects()


def draft_goal(project_id: str, hint: str) -> dict:
    prov = _provider()
    if not prov["api_key"]:
        return {"ok": True, "mode": "connection", "connection": connection_block(project_by_id(project_id))
                + f"\nThe operator asked you to write the goal from this hint:\n{hint}\n"}
    messages = [{"role": "system", "content": "Write a clear goal.md for a coding agent. Plain markdown. No preamble."},
                {"role": "user", "content": hint.strip() or "Describe a small, concrete software task."}]
    data = _chat(messages, None)
    text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    if not text:
        raise OPError("The model returned an empty goal.", 502, "provider")
    set_project_goal(project_id, text, source="AI draft")
    return {"ok": True, "mode": "saved", "goal": text}


def home_start(folder: str, goal: str, agents: int, separate: bool, run_local: bool, who: dict,
               tunnel: bool = True, folders: Optional[List[str]] = None) -> dict:
    if RUNTIME["crushed"]:
        raise OPError("System is in lockdown. Rearm before starting.", 423, "crushed")
    raw = (folder or "").strip() or CONFIG.get("workspace") or ""
    info = validate_workspace(raw)
    root = _ensure_dir(info)
    _apply_config_update({"workspace": root, "mode": "FULL_AUTO", "create_workspace": True}, who)
    proj = upsert_project(os.path.basename(root) or "Project", root, goal or None, agents or 1, separate, folders)
    warning = ""
    try:
        tc = CONFIG.get("tunnel", {})
        if tunnel and find_binary("cloudflared", tc.get("cloudflared_path", "")):
            info_t = TM.info("cloudflare")
            if info_t.get("status") not in ("online", "starting"):
                TM.start("cloudflare", who)
                warning = "Cloudflare tunnel is starting. The link updates when the public URL appears."
        elif tunnel:
            warning = "cloudflared is not installed. The connection uses this computer until you install it from Advanced."
    except OPError as e:
        warning = e.message
    started = None
    if run_local:
        if _provider()["api_key"]:
            started = start_runners(proj["id"])
        else:
            warning = (warning + " " if warning else "") + "No API key saved, so Start copied a connection instead of running agents here."
    return {"ok": True, "project_id": proj["id"], "connection": connection_block(proj),
            "warning": warning.strip(), "started": started, "projects": projects_public(True)}


# ------------------------------------------------------------------ auth helpers
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "cf-connecting-ip", "cf-ray",
                  "x-real-ip", "ngrok-trace-id", "forwarded", "x-original-host")


def client_ip(request: Request) -> str:
    for h in ("cf-connecting-ip", "x-real-ip"):
        if request.headers.get(h):
            return request.headers[h].strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else ""


def is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"):
        return False
    for h in _PROXY_HEADERS:
        if h in request.headers:
            return False
    hh = (request.headers.get("host") or "").lower()
    hostname = hh.rsplit(":", 1)[0] if not hh.startswith("[") else hh.split("]")[0].strip("[")
    return hostname in ("127.0.0.1", "localhost", "::1")


def require_ui(request: Request) -> Dict[str, Any]:
    if not is_local(request):
        raise OPError("This endpoint is only available from the OpenPath dashboard on the host machine.", 403,
                      "local_only")
    if not secure_eq(request.headers.get("x-openpath-ui-key", ""), UI_KEY):
        raise OPError("Missing or stale dashboard key. Reload the OpenPath dashboard.", 403, "ui_key")
    return {"agent": "Operator", "ip": "127.0.0.1", "role": "ui"}


def _require_bearer_sync(request: Request) -> Dict[str, Any]:
    ip = client_ip(request)
    now = time.time()
    with RUNTIME_LOCK:
        f = RUNTIME["auth_failures"].get(ip)
        if f and f["count"] >= 25 and now - f["first"] < 300:
            raise OPError("Too many failed authentication attempts. Try again in a few minutes.", 429, "rate_limited")
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    lane_who = authenticate_lane(token, ip) if token else None
    if lane_who:
        if RUNTIME["crushed"]:
            raise OPError("OpenPath is in emergency lockdown (MASTER STOP & CRUSH). The operator must rearm it.", 423,
                          "crushed")
        return lane_who
    if not token or not secure_eq(token, CONFIG.get("token", "")):
        with RUNTIME_LOCK:
            f = RUNTIME["auth_failures"].setdefault(ip, {"count": 0, "first": now})
            f["count"] += 1
            if f["count"] in (1, 5, 25):
                audit("AUTH", f"invalid bearer token from {ip}", "BLOCKED", origin="auth", remote_addr=ip,
                      detail={"path": request.url.path, "failures": f["count"]})
        raise OPError("Invalid or missing Bearer token. The token may have been rotated — ask the operator "
                      "for a fresh connection.md.", 401, "unauthorized")
    if RUNTIME["crushed"]:
        raise OPError("OpenPath is in emergency lockdown (MASTER STOP & CRUSH). The operator must rearm it.", 423,
                      "crushed")
    agent = (request.headers.get("x-openpath-agent") or "Remote Agent").strip()[:64] or "Remote Agent"
    track_agent(agent, ip)
    return bind_global_project({"agent": agent, "ip": ip, "role": "ai"})


def _publish_lane(who: Dict[str, Any]) -> None:
    """Publish the lane into this request's context.

    require_bearer used to set LANE inside a worker thread. Starlette copies the
    request context into that thread and throws the copy away, so the endpoint
    never saw the jail. Setting it here, on the request task, is what the
    endpoint's thread inherits.
    """
    if who.get("agent_id") and who.get("root"):
        LANE.set({"project_id": who.get("project_id"), "agent_id": who.get("agent_id"),
                  "root": who.get("root"), "name": who.get("agent")})
    else:
        LANE.set(None)


async def require_bearer(request: Request) -> Dict[str, Any]:
    who = await run_in_threadpool(_require_bearer_sync, request)
    _publish_lane(who)
    return who


async def require_ui_or_bearer(request: Request) -> Dict[str, Any]:
    if is_local(request) and secure_eq(request.headers.get("x-openpath-ui-key", ""), UI_KEY):
        LANE.set(None)
        return {"agent": "Operator", "ip": "127.0.0.1", "role": "ui"}
    return await require_bearer(request)


# ------------------------------------------------------------------ request models
class ExecRequest(BaseModel):
    cmd: str
    cwd: str = "."
    background: bool = False
    timeout: Optional[float] = None
    shell: Optional[str] = None
    wait: bool = True


class CrudRequest(BaseModel):
    op: str
    path: Optional[str] = "."
    content: Optional[str] = None
    encoding: Optional[str] = "utf-8"
    search: Optional[str] = None
    replace: Optional[str] = None
    replace_all: bool = False
    blocks: Optional[List[Dict[str, Any]]] = None
    files: Optional[Any] = None
    depth: Optional[int] = 4
    show_all: bool = False
    max_bytes: Optional[int] = None
    max_entries: Optional[int] = None


class ApproveRequest(BaseModel):
    command: Optional[str] = None
    content: Optional[str] = None
    whitelist: bool = False


class RejectRequest(BaseModel):
    reason: Optional[str] = None


class SnapshotRequest(BaseModel):
    message: Optional[str] = None


class RollbackRequest(BaseModel):
    commit: Optional[str] = None
    clean: bool = True


class TunnelControl(BaseModel):
    action: str
    provider: Optional[str] = None
    value: Optional[Any] = None


class UiExecRequest(BaseModel):
    cmd: str
    cwd: str = "."
    background: bool = False
    shell: Optional[str] = None
    timeout: Optional[float] = None


def _model_dict(m: BaseModel) -> Dict[str, Any]:
    return m.model_dump() if hasattr(m, "model_dump") else m.dict()  # pydantic v2 / v1


# ------------------------------------------------------------------ public
REMOTE_ROOT_HTML = """<!doctype html><meta charset=utf-8><title>OpenPath Gateway</title>
<body style="background:#141310;color:#E6E2DC;font:14px/1.6 Inter,system-ui,sans-serif;display:grid;place-items:center;height:100vh;margin:0">
<div style="max-width:520px;padding:28px;border:1px solid rgba(255,255,255,.1);border-radius:16px;background:rgba(33,31,28,.6)">
<h2 style="margin:0 0 8px;color:#FFB59E">OpenPath gateway is online</h2>
<p>This is an authenticated API endpoint. The control dashboard is only available on the host machine.</p>
<p style="color:#A38C85">Use the Bearer token from <code>connection.md</code> with <code>/api/handshake</code>.</p></div></body>"""


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> Response:
    if not is_local(request):
        return HTMLResponse(REMOTE_ROOT_HTML)
    try:
        html = INDEX_PATH.read_text(encoding="utf-8")
    except OSError:
        return HTMLResponse("<h1>index.html is missing next to server.py</h1>", status_code=500)
    html = html.replace("__OPENPATH_UI_KEY__", UI_KEY).replace("__OPENPATH_VERSION__", VERSION)
    return HTMLResponse(html)


@app.get("/design/OpeNpaTh.png")
def brand_mark() -> Response:
    mark = APP_DIR / "design" / "OpeNpaTh.png"
    if not mark.is_file():
        return Response(status_code=404)
    return FileResponse(mark, media_type="image/png")


@app.get("/api/ping")
def api_ping() -> Dict[str, Any]:
    return {"ok": True, "service": "openpath", "version": VERSION, "time": now_iso(),
            "locked": bool(RUNTIME["crushed"])}


# ------------------------------------------------------------------ AI (Bearer) API
@app.get("/api/handshake")
def api_handshake(who: Dict[str, Any] = Depends(require_bearer)) -> Dict[str, Any]:
    snap = None
    if (CONFIG.get("git_auto_snapshot") in ("session", "batch") and git_bin()
            and time.time() - RUNTIME.get("last_session_snapshot", 0) > 900):
        try:
            snap = git_snapshot(None, who, label=f"Session start · {who['agent']}")
            RUNTIME["last_session_snapshot"] = time.time()
        except OPError as e:
            snap = {"created": False, "reason": e.message}
    u = tunnel_urls()
    audit("HANDSHAKE", f"{who['agent']} connected", "OK", origin=who["agent"], remote_addr=who["ip"])
    return {"ok": True, "status": "DONE", "service": "openpath", "version": VERSION,
            "host": host_info(), "workspace": workspace_summary(), "mode": CONFIG.get("mode"),
            "mode_description": MODE_TEXT.get(CONFIG.get("mode", "")), "preset": CONFIG.get("preset"),
            "permissions": permissions_public(), "locked": CONFIG.get("workspace_locked"),
            "whitelist": CONFIG.get("whitelist", []), "protected_patterns": CONFIG.get("protected_patterns", []),
            "timeout": CONFIG.get("timeout"), "max_read_bytes": CONFIG.get("max_read_bytes"),
            "tools": available_tools(), "tunnels": u, "session_snapshot": snap, "agent": who["agent"],
            **lane_context(who)}


@app.post("/api/exec")
def api_exec(req: ExecRequest, request: Request, who: Dict[str, Any] = Depends(require_bearer)) -> JSONResponse:
    r = process_exec(_model_dict(req), who)
    return JSONResponse(r, status_code=202 if r["status"] in ("PENDING", "RUNNING") else 200)


@app.post("/api/crud")
def api_crud(req: CrudRequest, who: Dict[str, Any] = Depends(require_bearer)) -> JSONResponse:
    r = process_crud(_model_dict(req), who)
    return JSONResponse(r, status_code=202 if r["status"] == "PENDING" else 200)


@app.get("/api/tasks/{task_id}")
def api_task(task_id: str, who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    with TASK_LOCK:
        t = TASKS.get(task_id)
    if not t:
        raise OPError("Task not found (it may have expired or the server restarted).", 404, "not_found")
    return {"ok": True, "task": task_public(t, full=who["role"] == "ui")}


@app.get("/api/exec/processes")
def api_processes(who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    return {"ok": True, "processes": process_list()}


@app.get("/api/exec/output/{pid}")
def api_proc_output(pid: int, lines: int = 200, who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    with PROC_LOCK:
        mp = PROCS.get(pid) or SYNC_PROCS.get(pid)
    if not mp:
        raise OPError(f"PID {pid} is not a process started by OpenPath.", 404, "not_managed")
    n = int(clamp(lines, 1, 2000, 200))
    tail = list(mp.tail)[-n:]
    return {"ok": True, "pid": pid, "status": mp.status, "exit_code": mp.exit_code, "alive": mp.alive(),
            "lines": [{"stream": s, "text": t} for s, t in tail],
            "output": "\n".join(t for _s, t in tail)}


@app.post("/api/exec/kill/{pid}")
def api_kill(pid: int, who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    if who["role"] == "ai" and not CONFIG["permissions"].get("allow_exec"):
        raise OPError("Killing processes requires the 'allow_exec' permission.", 403, "permission")
    r = kill_managed(pid, reason=f"requested by {origin_label(who)}")
    audit("KILL", f"PID {pid}", "OK", decision="OPERATOR" if who["role"] == "ui" else "AUTO",
          origin=origin_label(who), remote_addr=who.get("ip", ""), detail=r)
    return {"ok": True, **r}


@app.get("/api/git/status")
def api_git_status(who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    return {"ok": True, **git_status(force=True)}


@app.post("/api/git/snapshot")
def api_git_snapshot(req: SnapshotRequest, who: Dict[str, Any] = Depends(require_ui_or_bearer)) -> Dict[str, Any]:
    if who["role"] == "ai" and CONFIG.get("workspace_locked"):
        raise OPError("Workspace is locked.", 423, "locked")
    label = "Manual" if who["role"] == "ui" else f"AI checkpoint · {who['agent']}"
    return {"ok": True, "status": "DONE", "result": git_snapshot(req.message, who, label=label)}


# ------------------------------------------------------------------ Local UI API
@app.get("/api/state")
def api_state(cursor: int = 0, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    logs, new_cursor, reset = logs_since(cursor)
    try:
        gs = git_status()
    except Exception as e:
        gs = {"available": False, "error": str(e)}
    procs = process_list()
    pend = pending_tasks()
    with RUNTIME_LOCK:
        stats = {"requests": RUNTIME["requests"], "blocked": RUNTIME["blocked"], "executed": RUNTIME["executed"],
                 "pending": len(pend), "processes": len([p for p in procs if p["alive"]])}
    ws_valid = validate_workspace(CONFIG.get("workspace", ""))
    return {
        "ok": True, "version": VERSION, "server_time": time.time(), "crushed": RUNTIME["crushed"],
        "last_crush": RUNTIME["last_crush"], "token": CONFIG.get("token", ""),
        "token_created": CONFIG.get("token_created"), "config": public_config(),
        "workspace": {"path": ws_root(), "exists": os.path.isdir(ws_root()), "locked": CONFIG.get("workspace_locked"),
                      "name": os.path.basename(ws_root()) or ws_root(), "warnings": ws_valid.get("warnings", [])},
        "mode": CONFIG.get("mode"), "logs": logs, "cursor": new_cursor, "logs_reset": reset,
        "processes": procs, "pending": pend, "recent_tasks": recent_tasks(),
        "tunnels": {"cloudflare": TM.info("cloudflare"), "ngrok": TM.info("ngrok"), "urls": tunnel_urls()},
        "git": gs, "agents": agents_public(), "host": host_info(), "stats": stats,
        "shells": detect_shells(), "tools": available_tools(), "hard_blacklist": [label for label, _ in HARD_BLACKLIST],
        "port": NET["port"], "platform": "windows" if IS_WIN else ("macos" if IS_MAC else "linux"),
        "projects": projects_public(True), "connection": connection_block(),
    }


def _apply_config_update(upd: Dict[str, Any], who: Dict[str, Any]) -> List[str]:
    changed: List[str] = []
    errors: List[str] = []

    def _list(v: Any) -> List[str]:
        if isinstance(v, str):
            v = [x for x in re.split(r"[\n,]", v)]
        if not isinstance(v, list):
            raise OPError("Expected a list of strings.", 400, "bad_config")
        out: List[str] = []
        for x in v:
            s = str(x).strip()
            if s and s not in out:
                out.append(s[:300])
        return out[:500]

    with CONFIG_LOCK:
        for key, val in upd.items():
            if key == "workspace":
                info = validate_workspace(str(val))
                if not info["ok"]:
                    if info.get("can_create") and upd.get("create_workspace"):
                        try:
                            os.makedirs(info["path"], exist_ok=True)
                        except OSError as e:
                            raise OPError(f"Could not create folder: {e}", 400, "bad_workspace")
                        info = validate_workspace(info["path"])
                    if not info["ok"]:
                        raise OPError(info["error"] or "Invalid workspace folder.", 400, "bad_workspace")
                if os.path.normcase(info["path"]) != os.path.normcase(ws_root()):
                    CONFIG["workspace"] = info["path"]
                    RUNTIME["last_session_snapshot"] = 0.0
                    git_invalidate()
                    changed.append("workspace")
            elif key == "create_workspace":
                continue
            elif key == "workspace_locked":
                if RUNTIME["crushed"] and not val:
                    raise OPError("System is crushed — use Rearm to unlock the workspace.", 423, "crushed")
                CONFIG["workspace_locked"] = bool(val)
                changed.append(key)
            elif key == "mode":
                if val not in MODES:
                    raise OPError(f"mode must be one of {MODES}", 400, "bad_config")
                CONFIG["mode"] = val
                changed.append(key)
            elif key == "preset":
                if val not in ("full", "readonly", "custom"):
                    raise OPError("preset must be full, readonly or custom", 400, "bad_config")
                CONFIG["preset"] = val
                if val in PRESET_PERMS:
                    CONFIG["permissions"] = dict(PRESET_PERMS[val])
                changed.append(key)
            elif key == "permissions":
                if not isinstance(val, dict):
                    raise OPError("permissions must be an object", 400, "bad_config")
                for pk in ("allow_read", "allow_write", "allow_patch", "allow_delete", "allow_exec"):
                    if pk in val:
                        CONFIG["permissions"][pk] = bool(val[pk])
                if "preset" not in upd and CONFIG["permissions"] not in PRESET_PERMS.values():
                    CONFIG["preset"] = "custom"
                changed.append(key)
            elif key == "shell":
                if val not in SHELL_NAMES:
                    raise OPError(f"shell must be one of {SHELL_NAMES}", 400, "bad_config")
                CONFIG["shell"] = val
                changed.append(key)
            elif key == "timeout":
                CONFIG["timeout"] = int(clamp(val, 5, 7200, 120))
                changed.append(key)
            elif key == "max_read_bytes":
                CONFIG["max_read_bytes"] = int(clamp(val, 1024, 200 * 1024 * 1024, 2 * 1024 * 1024))
                changed.append(key)
            elif key == "max_output_bytes":
                CONFIG["max_output_bytes"] = int(clamp(val, 4096, 50 * 1024 * 1024, 1024 * 1024))
                changed.append(key)
            elif key == "approval_timeout":
                CONFIG["approval_timeout"] = int(clamp(val, 60, 86400 * 7, 3600))
                changed.append(key)
            elif key in ("inject_ci_env", "strict_path_guard", "heartbeat"):
                CONFIG[key] = bool(val)
                changed.append(key)
            elif key == "access":
                if val not in ("folder", "full"):
                    raise OPError("access must be folder or full", 400, "bad_config")
                CONFIG["access"] = val
                if val == "full":
                    CONFIG["permissions"] = dict(PRESET_PERMS["full"])
                    CONFIG["preset"] = "full"
                    CONFIG["strict_path_guard"] = False
                else:
                    CONFIG["strict_path_guard"] = True
                changed.append("access")
            elif key in ("whitelist", "custom_blacklist", "protected_patterns", "excluded_dirs"):
                CONFIG[key] = _list(val)
                changed.append(key)
            elif key == "git_auto_snapshot":
                if val not in ("off", "session", "batch"):
                    raise OPError("git_auto_snapshot must be off, session or batch", 400, "bad_config")
                CONFIG[key] = val
                changed.append(key)
            elif key == "git_max_snapshots":
                CONFIG[key] = int(clamp(val, 5, 1000, 50))
                git_invalidate()
                changed.append(key)
            elif key == "tunnel":
                if not isinstance(val, dict):
                    raise OPError("tunnel must be an object", 400, "bad_config")
                tc = CONFIG["tunnel"]
                for tk, tv in val.items():
                    if tk in ("cloudflared_path", "ngrok_path", "cf_named_url", "custom_url"):
                        s = str(tv or "").strip()
                        if tk in ("cf_named_url", "custom_url") and s and not re.match(r"^https?://", s):
                            raise OPError(f"{tk} must start with http:// or https://", 400, "bad_config")
                        tc[tk] = s.rstrip("/") if tk.endswith("url") else s
                    elif tk in ("ngrok_authtoken", "cf_tunnel_token"):
                        s = str(tv or "").strip()
                        if s.startswith("•"):
                            continue  # masked value echoed back unchanged
                        tc[tk] = s
                    elif tk == "ngrok_region":
                        if tv not in ("auto", "us", "eu", "ap", "au", "sa", "jp", "in"):
                            raise OPError("Invalid ngrok region", 400, "bad_config")
                        tc[tk] = tv
                    elif tk == "cf_mode":
                        if tv not in ("quick", "named"):
                            raise OPError("cf_mode must be quick or named", 400, "bad_config")
                        tc[tk] = tv
                    elif tk in ("run_simultaneous", "auto_reconnect"):
                        tc[tk] = bool(tv)
                    elif tk == "autostart":
                        if tv not in ("none", "cloudflare", "ngrok", "both"):
                            raise OPError("autostart must be none, cloudflare, ngrok or both", 400, "bad_config")
                        tc[tk] = tv
                    else:
                        errors.append(f"tunnel.{tk}")
                _VERSION_CACHE.clear()
                changed.append("tunnel")
            elif key == "provider":
                if not isinstance(val, dict):
                    raise OPError("provider must be an object", 400, "bad_config")
                pr = CONFIG.setdefault("provider", dict(default_config()["provider"]))
                for pk, pv in val.items():
                    if pk == "base_url":
                        s = str(pv or "").strip().rstrip("/")
                        if s and not re.match(r"^https?://", s):
                            raise OPError("provider.base_url must start with http:// or https://", 400, "bad_config")
                        if s:
                            pr["base_url"] = s
                    elif pk == "model":
                        s = str(pv or "").strip()[:120]
                        if s:
                            pr["model"] = s
                    elif pk == "api_key":
                        s = str(pv or "").strip()
                        if s.startswith("\u2022"):
                            continue
                        pr["api_key"] = s
                    elif pk == "concurrency":
                        pr["concurrency"] = int(clamp(pv, 1, 20, 4))
                    elif pk == "step_budget":
                        pr["step_budget"] = int(clamp(pv, 1, 100, 20))
                    elif pk == "preset":
                        preset = _PROVIDER_PRESETS.get(str(pv))
                        if not preset:
                            raise OPError("provider preset must be openai or grok", 400, "bad_config")
                        pr["base_url"] = preset["base_url"]
                        pr["model"] = preset["model"]
                    else:
                        errors.append(f"provider.{pk}")
                changed.append("provider")
            else:
                errors.append(key)
        save_config()
    if changed:
        audit("CONFIG", "updated: " + ", ".join(sorted(set(changed))), "OK", decision="OPERATOR",
              origin=origin_label(who), detail={"keys": sorted(set(changed)), "ignored": errors})
    return changed


@app.post("/api/config/update")
def api_config_update(payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    changed = _apply_config_update(payload, who)
    return {"ok": True, "changed": changed, "config": public_config()}


@app.post("/api/config/reset")
def api_config_reset(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    d = default_config()
    with CONFIG_LOCK:
        keep = {k: CONFIG[k] for k in ("workspace", "token", "token_created")}
        keep_tunnel = {k: CONFIG["tunnel"].get(k, "") for k in ("ngrok_authtoken", "cf_tunnel_token",
                                                                 "cloudflared_path", "ngrok_path")}
        keep_key = (CONFIG.get("provider") or {}).get("api_key", "")
        CONFIG.clear()
        CONFIG.update(d)
        CONFIG.update(keep)
        CONFIG["tunnel"].update(keep_tunnel)
        if keep_key:
            CONFIG["provider"]["api_key"] = keep_key
        if RUNTIME["crushed"]:
            CONFIG["workspace_locked"] = True
            CONFIG["mode"] = "MANUAL_APPROVAL"
        save_config()
    audit("CONFIG", "reset to safe defaults", "OK", decision="OPERATOR", origin=origin_label(who))
    return {"ok": True, "config": public_config()}


@app.get("/api/fs/validate")
def api_fs_validate(path: str = "", who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, **validate_workspace(path)}


@app.get("/api/fs/browse")
def api_fs_browse(path: str = "", files: int = 0, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    p = os.path.expandvars(os.path.expanduser(path.strip().strip('"'))) if path else str(Path.home())
    p = os.path.realpath(p)
    if not os.path.isdir(p):
        p = os.path.dirname(p) if os.path.isdir(os.path.dirname(p)) else str(Path.home())
    dirs, fls = [], []
    err = ""
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if e.is_dir():
                        dirs.append({"name": e.name, "path": e.path, "hidden": e.name.startswith(".")})
                    elif files:
                        fls.append({"name": e.name, "path": e.path, "size": e.stat().st_size})
                except OSError:
                    continue
    except OSError as e:
        err = str(e)
    dirs.sort(key=lambda x: (x["hidden"], x["name"].lower()))
    fls.sort(key=lambda x: x["name"].lower())
    drives: List[str] = []
    if IS_WIN:
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            if os.path.exists(f"{letter}:\\"):
                drives.append(f"{letter}:\\")
    parent = os.path.dirname(p)
    return {"ok": True, "path": p, "parent": parent if parent != p else "", "dirs": dirs[:1000],
            "files": fls[:1000], "drives": drives, "home": str(Path.home()), "sep": os.sep, "error": err}


@app.get("/api/ui/tree")
def api_ui_tree(path: str = ".", depth: int = 6, show_all: int = 0,
                who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, **do_tree({"path": path, "depth": depth, "show_all": bool(show_all), "max_entries": 4000})}


@app.get("/api/ui/file")
def api_ui_file(path: str, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    abs_p, rel = resolve_in_jail(path)
    if os.path.normcase(abs_p) in _internal_files():
        raise OPError("OpenPath internal file.", 403, "protected")
    if not os.path.isfile(abs_p):
        raise OPError("Not a file.", 404, "not_found")
    size = os.path.getsize(abs_p)
    with open(abs_p, "rb") as f:
        data = f.read(512 * 1024 + 1)
    trunc = len(data) > 512 * 1024
    data = data[:512 * 1024]
    if is_binary_bytes(data):
        return {"ok": True, "path": rel, "size": size, "binary": True, "content": "", "truncated": trunc,
                "protected": bool(is_protected(rel))}
    return {"ok": True, "path": rel, "size": size, "binary": False, "content": decode_bytes(data),
            "truncated": trunc, "protected": bool(is_protected(rel))}


@app.post("/api/ui/exec")
def api_ui_exec(req: UiExecRequest, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    p = _model_dict(req)
    if RUNTIME["crushed"]:
        raise OPError("System is in lockdown. Rearm first.", 423, "crushed")
    if p.get("background"):
        return process_exec(p, who)
    p["wait"] = False
    return process_exec(p, who)


@app.post("/api/tunnel/control")
def api_tunnel_control(req: TunnelControl, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    a = (req.action or "").lower()
    prov = (req.provider or "").lower()
    if a in ("start", "stop", "restart", "install", "ping") and prov not in TM.t:
        raise OPError("provider must be 'cloudflare' or 'ngrok'.", 400, "bad_provider")
    if a == "start":
        return {"ok": True, "tunnel": TM.start(prov, who)}
    if a == "stop":
        TM.stop(prov, origin=who)
        return {"ok": True, "tunnel": TM.info(prov)}
    if a == "restart":
        TM.stop(prov, quiet=True)
        time.sleep(0.4)
        return {"ok": True, "tunnel": TM.start(prov, who)}
    if a == "ping":
        return {"ok": True, "probe": TM.ping_one(prov), "tunnel": TM.info(prov)}
    if a == "save_authtoken":
        return {"ok": True, **ngrok_save_authtoken(str(req.value or ""), who)}
    if a == "set_custom_url":
        _apply_config_update({"tunnel": {"custom_url": str(req.value or "")}}, who)
        return {"ok": True, "urls": tunnel_urls()}
    if a == "set_simultaneous":
        _apply_config_update({"tunnel": {"run_simultaneous": bool(req.value)}}, who)
        return {"ok": True}
    if a == "install":
        hint = install_hint(prov)
        runnable = [c for c in hint["commands"] if c.get("runnable")]
        if not runnable:
            raise OPError("No automatic installer for this OS. Use the manual instructions.", 400, "no_installer")
        cmd = runnable[0]["cmd"]
        try:
            sname, _ = resolve_shell("auto")
        except OPError:
            sname = None
        res = start_background(cmd, ws_root() if os.path.isdir(ws_root()) else str(Path.home()), ".", sname,
                               {"role": "ui", "agent": f"Installer ({prov})"})
        audit("TUNNEL", f"install {prov}: {cmd}", "STARTED", decision="OPERATOR", origin=origin_label(who),
              detail=res)
        _VERSION_CACHE.clear()
        return {"ok": True, "process": res, "command": cmd}
    raise OPError("Unknown action.", 400, "bad_action")


@app.get("/api/tasks")
def api_tasks(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "pending": pending_tasks(), "recent": recent_tasks(50)}


@app.post("/api/tasks/{task_id}/approve")
def api_task_approve(task_id: str, req: ApproveRequest, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "task": approve_task(task_id, req.command, req.content, req.whitelist, who)}


@app.post("/api/tasks/{task_id}/reject")
def api_task_reject(task_id: str, req: RejectRequest, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "task": reject_task(task_id, req.reason or "", who)}


@app.get("/api/git/show")
def api_git_show(commit: str, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, **git_show(commit)}


@app.post("/api/git/rollback")
def api_git_rollback(req: RollbackRequest, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "result": git_rollback(req.commit, req.clean, who)}


@app.post("/api/git/prune")
def api_git_prune(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "result": git_prune(who)}


@app.post("/api/system/rotate-token")
def api_rotate(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "token": rotate_token(who)}


@app.post("/api/system/crush")
def api_crush(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "report": crush(who)}


@app.post("/api/system/rearm")
def api_rearm(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, **rearm(who)}


@app.get("/api/connection-md")
def api_connection_md(download: int = 0, who: Dict[str, Any] = Depends(require_ui)) -> Response:
    md = build_connection_md()
    headers = {"Content-Disposition": 'attachment; filename="connection.md"'} if download else {}
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8", headers=headers)


@app.get("/api/sdk")
def api_sdk(download: int = 0, raw: int = 0, who: Dict[str, Any] = Depends(require_ui)) -> Response:
    src = sdk_source(inject=not raw)
    headers = {"Content-Disposition": 'attachment; filename="openpath_client.py"'} if download else {}
    return PlainTextResponse(src, media_type="text/x-python; charset=utf-8", headers=headers)


@app.post("/api/selftest")
def api_selftest(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    results = [dict(http_probe(f"http://127.0.0.1:{NET['port']}", 4), provider="local")]
    for n in ("cloudflare", "ngrok"):
        t = TM.t[n]
        if t.url and t.status == "online":
            r = TM.ping_one(n) or http_probe(t.url)
            results.append(dict(r, provider=n))
    cu = CONFIG["tunnel"].get("custom_url")
    if cu:
        results.append(dict(http_probe(cu), provider="custom"))
    return {"ok": True, "results": results}


@app.get("/api/audit")
def api_audit(q: str = "", category: str = "all", limit: int = 200, offset: int = 0,
              who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    assert AUDIT is not None
    return {"ok": True, "events": AUDIT.query(q, category, int(clamp(limit, 1, 2000, 200)), max(0, offset)),
            "counts": AUDIT.counts()}


@app.get("/api/audit/export")
def api_audit_export(format: str = "json", q: str = "", category: str = "all",
                     who: Dict[str, Any] = Depends(require_ui)) -> Response:
    assert AUDIT is not None
    rows = AUDIT.query(q, category, 50000, 0)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "time", "type", "target", "decision", "status", "duration_ms", "exit_code", "origin",
                    "remote_addr", "detail"])
        for r in rows:
            w.writerow([r["id"], r["time"], r["type"], r["target"], r["decision"], r["status"], r["duration_ms"],
                        r["exit_code"], r["origin"], r["remote_addr"], json.dumps(r["detail"])[:30000]])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="openpath-audit-{stamp}.csv"'})
    return PlainTextResponse(json.dumps(rows, indent=2, default=str), media_type="application/json",
                             headers={"Content-Disposition": f'attachment; filename="openpath-audit-{stamp}.json"'})


@app.get("/api/audit/{event_id}")
def api_audit_event(event_id: int, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    assert AUDIT is not None
    ev = AUDIT.get(event_id)
    if not ev:
        raise OPError("Event not found.", 404, "not_found")
    return {"ok": True, "event": ev}


@app.post("/api/audit/{event_id}/recheck")
def api_audit_recheck(event_id: int, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    """Re-evaluate a past event against the CURRENT rules (would it be allowed now?)."""
    assert AUDIT is not None
    ev = AUDIT.get(event_id)
    if not ev:
        raise OPError("Event not found.", 404, "not_found")
    verdicts: List[str] = []
    allowed = True
    if ev["type"] == "EXEC":
        cmd = ev["target"] or ""
        hit = blacklist_hit(cmd)
        if hit:
            allowed = False
            verdicts.append(f"Safety Shield would block it ({hit}).")
        try:
            cwd_abs, _ = resolve_in_jail(ev["detail"].get("cwd") or ".")
            v = path_guard(cmd, cwd_abs) if CONFIG.get("strict_path_guard") else None
            if v:
                allowed = False
                verdicts.append(f"Path Jail would block it: {v}.")
        except OPError as e:
            allowed = False
            verdicts.append(e.message)
        if not CONFIG["permissions"].get("allow_exec"):
            allowed = False
            verdicts.append("allow_exec is OFF.")
        if allowed:
            verdicts.append("Would require approval." if needs_approval("exec", "exec", cmd)
                            else "Would run automatically in the current mode.")
    elif ev["type"] in PERM_FOR_OP or ev["type"].lower() in PERM_FOR_OP:
        op = ev["type"].lower()
        path = ev["detail"].get("path") or ev["target"] or "."
        try:
            abs_p, rel = resolve_in_jail(path if not path.startswith("batch") else ".")
            guard_path(abs_p, rel, op in MUTATING_OPS)
        except OPError as e:
            allowed = False
            verdicts.append(e.message)
        if not CONFIG["permissions"].get(PERM_FOR_OP[op]):
            allowed = False
            verdicts.append(f"{PERM_FOR_OP[op]} is OFF.")
        if allowed:
            verdicts.append("Would require approval." if needs_approval("crud", op) else "Would run automatically.")
    else:
        verdicts.append("Not a command or file event — nothing to re-check.")
    return {"ok": True, "allowed": allowed, "verdicts": verdicts, "mode": CONFIG.get("mode")}


def _ui_project(project_id: str) -> dict:
    proj = project_by_id(project_id)
    if not proj:
        raise OPError("Project not found.", 404, "not_found")
    return proj


def _bearer_project(who: dict) -> dict:
    proj = project_for_who(who)
    if not proj:
        raise OPError("No project yet. Click Start on the OpenPath home screen.", 404, "no_project")
    return proj


_PICK_LOCK = threading.Lock()
_WIN_PICK = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$start = $env:OPENPATH_PICK_START
$dlg = New-Object System.Windows.Forms.OpenFileDialog
$dlg.Title = "Choose a folder"
$dlg.InitialDirectory = $start
$dlg.Filter = "Folder|*.folder"
$dlg.CheckFileExists = $false
$dlg.CheckPathExists = $true
$dlg.ValidateNames = $false
$dlg.FileName = "Select this folder"
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.StartPosition = "CenterScreen"
$owner.Size = New-Object System.Drawing.Size(1, 1)
$owner.Opacity = 0
$null = $owner.Show()
$owner.Activate()
try { $ok = $dlg.ShowDialog($owner) } finally { $owner.Close() }
if ($ok -eq [System.Windows.Forms.DialogResult]::OK) {
  $p = $dlg.FileName
  if ((Split-Path -Leaf $p) -eq "Select this folder") { $p = Split-Path -Parent $p }
  if ($p) { [Console]::Out.WriteLine($p) }
}
"""


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _run_picker(argv: List[str], env: dict, timeout: int = 180, hide: bool = False) -> str:
    kwargs: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "env": env, "text": True}
    if hide and IS_WIN:
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        kwargs["startupinfo"] = startup
    proc = subprocess.Popen(argv, **kwargs)  # noqa: S603 — fixed argv, local operator dialog
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        raise OPError("The folder window stayed open too long and was closed.", 408, "picker_timeout")
    text = (out or "").strip()
    if text:
        return text.splitlines()[-1].strip()
    if proc.returncode in (0, 1, None):
        return ""
    msg = (err or "").strip() or f"Folder window exited {proc.returncode}"
    raise OPError(msg[:300], 500, "picker")


def _clean_picked(path: str) -> str:
    path = (path or "").strip().strip('"').strip("'")
    if not path:
        return ""
    if os.path.isdir(path):
        return path
    parent = os.path.dirname(path)
    leaf = os.path.basename(path).lower()
    if leaf in ("select this folder", "folder selection") and os.path.isdir(parent):
        return parent
    if os.path.isdir(parent) and not os.path.exists(path):
        return parent
    return ""


def _pick_windows(start: str) -> str:
    fd, name = tempfile.mkstemp(prefix="openpath-pick-", suffix=".ps1")
    os.close(fd)
    try:
        Path(name).write_text(_WIN_PICK, encoding="utf-8-sig")
        env = os.environ.copy()
        env["OPENPATH_PICK_START"] = start
        exe = shutil.which("powershell") or shutil.which("powershell.exe") or "powershell.exe"
        out = _run_picker([exe, "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", name], env, hide=False)
    finally:
        try:
            os.remove(name)
        except OSError:
            pass
    return _clean_picked(out)


def _pick_mac(start: str) -> str:
    script = (
        "try\n"
        'set startPath to system attribute "OPENPATH_PICK_START"\n'
        'set p to POSIX path of (choose folder with prompt "Choose a folder" default location POSIX file startPath)\n'
        "return p\n"
        "on error number -128\n"
        'return ""\n'
        "end try\n"
    )
    env = os.environ.copy()
    env["OPENPATH_PICK_START"] = start
    return _clean_picked(_run_picker(["osascript", "-e", script], env))


def _pick_linux(start: str) -> str:
    if shutil.which("zenity"):
        argv = ["zenity", "--file-selection", "--directory", "--title=Choose a folder",
                "--filename", start if start.endswith(os.sep) else start + os.sep]
    elif shutil.which("kdialog"):
        argv = ["kdialog", "--getexistingdirectory", start, "--title", "Choose a folder"]
    elif shutil.which("yad"):
        argv = ["yad", "--file-selection", "--directory", "--title=Choose a folder", "--filename", start]
    else:
        raise OPError("No folder window found. Install zenity or kdialog, or type the folder path.", 400, "picker")
    return _clean_picked(_run_picker(argv, os.environ.copy()))


def native_pick_folder(initial: str = "") -> Dict[str, Any]:
    if not _PICK_LOCK.acquire(blocking=False):
        raise OPError("A folder window is already open.", 409, "picker_busy")
    try:
        start = (initial or "").strip().strip('"').strip("'")
        start = os.path.expandvars(os.path.expanduser(start)) if start else str(Path.home())
        if not os.path.isdir(start):
            start = str(Path.home())
        if IS_WIN:
            path = _pick_windows(start)
        elif IS_MAC:
            path = _pick_mac(start)
        else:
            path = _pick_linux(start)
        if not path:
            return {"ok": True, "cancelled": True, "path": ""}
        path = os.path.realpath(path)
        if not os.path.isdir(path):
            raise OPError("That selection is not a folder.", 400, "bad_workspace")
        return {"ok": True, "cancelled": False, "path": path, "info": validate_workspace(path)}
    finally:
        _PICK_LOCK.release()


def relaunch_elevated() -> Dict[str, Any]:
    """Ask Windows for an Administrator window, then close this one so the new process can take the port."""
    if not IS_WIN:
        raise OPError("On macOS or Linux, quit OpenPath and start it again with sudo if you need the root user. "
                      "Full access already uses the account that started OpenPath.", 400, "not_windows")
    if is_process_admin():
        return {"ok": True, "already": True, "restarting": False}
    port = int(NET["port"])
    host = str(NET["host"] or "127.0.0.1")
    probe = host if re.match(r"^\d+\.\d+\.\d+\.\d+$", host) else "127.0.0.1"
    exe = sys.executable
    frozen = bool(getattr(sys, "frozen", False))
    wd = str(DATA_DIR if frozen else APP_DIR)
    launch = _ps_quote(exe) if frozen else f"{_ps_quote(exe)} {_ps_quote(str(APP_DIR / 'server.py'))}"
    data_line = ""
    if os.environ.get("OPENPATH_DATA_DIR"):
        data_line = f"$env:OPENPATH_DATA_DIR = {_ps_quote(os.environ['OPENPATH_DATA_DIR'])}\n"
    body = (
        "$deadline = (Get-Date).AddSeconds(30)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "  $busy = $false\n"
        "  try {\n"
        "    $client = New-Object System.Net.Sockets.TcpClient\n"
        f"    $client.Connect({_ps_quote(probe)}, {port})\n"
        "    $client.Close()\n"
        "    $busy = $true\n"
        "  } catch { $busy = $false }\n"
        "  if (-not $busy) { break }\n"
        "  Start-Sleep -Milliseconds 400\n"
        "}\n"
        f"{data_line}Set-Location -LiteralPath {_ps_quote(wd)}\n"
        f"& {launch} --host {_ps_quote(host)} --port {port} --open\n"
    )
    fd, name = tempfile.mkstemp(prefix="openpath-admin-", suffix=".ps1")
    os.close(fd)
    Path(name).write_text(body, encoding="utf-8-sig")
    from ctypes import wintypes

    class SHELLEXECUTEINFO(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        )

    sei = SHELLEXECUTEINFO()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = shutil.which("powershell") or "powershell.exe"
    sei.lpParameters = "-NoProfile -ExecutionPolicy Bypass -File " + _ps_quote(name)
    sei.lpDirectory = wd
    sei.nShow = 1
    shell_exec = ctypes.windll.shell32.ShellExecuteExW
    shell_exec.argtypes = [ctypes.POINTER(SHELLEXECUTEINFO)]
    shell_exec.restype = wintypes.BOOL
    if not shell_exec(ctypes.byref(sei)):
        err = ctypes.get_last_error()
        if err in (5, 1223):
            raise OPError("Windows did not grant Administrator. OpenPath is still the current user.", 400, "elevate_denied")
        raise OPError(f"Windows did not start the Administrator window ({err}).", 400, "elevate_denied")
    if sei.hProcess:
        ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    threading.Timer(1.2, lambda: os._exit(0)).start()
    return {"ok": True, "already": False, "restarting": True}


@app.post("/api/dialog/folder")
def api_dialog_folder(payload: Optional[Dict[str, Any]] = Body(default=None), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return native_pick_folder(str((payload or {}).get("initial") or ""))


@app.post("/api/system/elevate")
def api_elevate(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return relaunch_elevated()


@app.post("/api/home/start")
def api_home_start(payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    raw_folders = payload.get("folders")
    folders = [str(x) for x in raw_folders] if isinstance(raw_folders, list) else None
    return home_start(str(payload.get("folder") or ""), str(payload.get("goal") or ""),
                      int(payload.get("agents") or 1), bool(payload.get("separate")),
                      bool(payload.get("run_local")), who, bool(payload.get("tunnel", True)), folders)


@app.get("/api/projects")
def api_projects(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    return {"ok": True, "projects": projects_public(True), "connection": connection_block()}


@app.post("/api/projects/{project_id}/select")
def api_project_select(project_id: str, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    proj = _ui_project(project_id)
    with PROJECT_LOCK:
        PROJECTS["active_id"] = proj["id"]
        _save_projects()
    _apply_config_update({"workspace": proj["root"]}, who)
    return {"ok": True, "connection": connection_block(proj), "projects": projects_public(True)}


@app.post("/api/projects/{project_id}/goal")
def api_project_goal(project_id: str, payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    set_project_goal(project_id, str(payload.get("goal") if payload.get("goal") is not None else payload.get("text") or ""))
    return {"ok": True, "projects": projects_public(True), "connection": connection_block(project_by_id(project_id))}


@app.post("/api/projects/{project_id}/agents")
def api_project_agents(project_id: str, payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    folders = payload.get("folders") if isinstance(payload.get("folders"), list) else []
    with PROJECT_LOCK:
        proj = _ui_project(project_id)
        ensure_agents(proj, int(payload.get("count") or 1), bool(payload.get("separate")), [str(x) for x in folders])
        _fanout_goal(proj)
        add_step(proj, "OpenPath", f"{len(proj.get('agents') or [])} agent lane(s)")
        _save_projects()
    return {"ok": True, "projects": projects_public(True), "connection": connection_block(project_by_id(project_id))}


@app.post("/api/projects/{project_id}/draft-goal")
def api_project_draft(project_id: str, payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    _ui_project(project_id)
    return draft_goal(project_id, str(payload.get("hint") or ""))


@app.post("/api/projects/{project_id}/start")
def api_project_start(project_id: str, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    _ui_project(project_id)
    if RUNTIME["crushed"]:
        raise OPError("System is in lockdown. Rearm before starting agents.", 423, "crushed")
    _apply_config_update({"mode": "FULL_AUTO"}, who)
    started = start_runners(project_id)
    return {"ok": True, **started, "connection": connection_block(project_by_id(project_id))}


@app.post("/api/projects/{project_id}/stop")
def api_project_stop(project_id: str, who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    _ui_project(project_id)
    stop_runners(project_id)
    return {"ok": True, "projects": projects_public(True)}


@app.post("/api/projects/{project_id}/say")
def api_project_say(project_id: str, payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    proj = _ui_project(project_id)
    msg = post_message(proj, "operator", str(payload.get("to") or "all"), str(payload.get("body") or ""))
    return {"ok": True, "message": msg}


@app.get("/api/team/goal")
def api_team_goal(who: Dict[str, Any] = Depends(require_bearer)) -> Dict[str, Any]:
    proj = _bearer_project(who)
    return {"ok": True, "goal": proj.get("goal") or "", "project": proj.get("name"), "agent": who.get("agent")}


@app.post("/api/team/say")
def api_team_say(payload: Dict[str, Any] = Body(...), who: Dict[str, Any] = Depends(require_bearer)) -> Dict[str, Any]:
    proj = _bearer_project(who)
    msg = post_message(proj, who.get("agent") or "Agent", str(payload.get("to") or "all"), str(payload.get("body") or ""))
    return {"ok": True, "message": msg}


@app.get("/api/team/inbox")
def api_team_inbox(since: float = 0, who: Dict[str, Any] = Depends(require_bearer)) -> Dict[str, Any]:
    proj = _bearer_project(who)
    msgs = [m for m in (proj.get("messages") or []) if float(m.get("ts") or 0) > float(since or 0)]
    return {"ok": True, "messages": msgs[-100:]}


@app.post("/api/audit/clear")
def api_audit_clear(who: Dict[str, Any] = Depends(require_ui)) -> Dict[str, Any]:
    assert AUDIT is not None
    AUDIT.clear()
    audit("SYSTEM", "audit log cleared", "OK", decision="OPERATOR", origin=origin_label(who))
    return {"ok": True}


# =============================================================================
# Entrypoint
# =============================================================================
def _port_free(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _openpath_at(port: int) -> bool:
    """True when this port is already an OpenPath dashboard."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return data.get("service") == "openpath"
    except (OSError, urllib.error.URLError, ValueError, TimeoutError):
        return False


def _hold_frozen_window() -> None:
    """A double-clicked Windows exe closes its window the moment the process exits."""
    if getattr(sys, "frozen", False) and os.name == "nt":
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass


def _windows_install_layout() -> Tuple[Path, Path, Path, bool]:
    """Install folder, desktop, Start Menu folder, and whether to register uninstall.

    OPENPATH_INSTALL_DIR keeps an automated check off the real desktop.
    """
    override = os.environ.get("OPENPATH_INSTALL_DIR")
    if override:
        root = Path(override).expanduser()
        return root, root / "Desktop", root / "Start Menu", False
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    root = Path(local) / "OpeNpaTh"
    desktop = _windows_shell_folder("Desktop", Path.home() / "Desktop")
    programs = _windows_shell_folder(
        "Programs",
        Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    )
    return root, desktop, programs / "OpeNpaTh", True


def _windows_shell_folder(value_name: str, fallback: Path) -> Path:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            raw, _ = winreg.QueryValueEx(key, value_name)
        path = Path(os.path.expandvars(str(raw)))
        return path if str(path) else fallback
    except OSError:
        return fallback


def _write_shortcut(lnk: Path, target: str, arguments: str, workdir: str) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    # _ps_quote is defined later in this module; this runs only after import.
    script = "\n".join([
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s)" % _ps_quote(str(lnk)),
        "$s.TargetPath=%s" % _ps_quote(target),
        "$s.Arguments=%s" % _ps_quote(arguments),
        "$s.WorkingDirectory=%s" % _ps_quote(workdir),
        "$s.IconLocation=%s" % _ps_quote(target + ",0"),
        "$s.Description='OpeNpaTh'",
        "$s.Save()",
    ])
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=False, timeout=30,
                   capture_output=True, text=True)


def _register_uninstall(root: Path, exe: Path) -> None:
    import winreg
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OpeNpaTh"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        values = {
            "DisplayName": "OpeNpaTh",
            "DisplayVersion": VERSION,
            "Publisher": "OpenPath",
            "InstallLocation": str(root),
            "DisplayIcon": str(exe),
            "UninstallString": '"%s" --uninstall' % exe,
            "NoModify": 1,
            "NoRepair": 1,
        }
        for name, value in values.items():
            if isinstance(value, int):
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


def _remove_uninstall_key() -> None:
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OpeNpaTh")
    except OSError:
        pass


def install_windows_app(source: Path) -> Path:
    """Copy the exe into the user account and add the shortcuts other software has."""
    root, desktop, start_folder, registry = _windows_install_layout()
    root.mkdir(parents=True, exist_ok=True)
    installed = root / "OpeNpaTh.exe"
    shutil.copy2(source, installed)
    sibling = source.parent / "op.exe"
    command = root / "op.exe"
    if sibling.is_file() and sibling.resolve() != command.resolve():
        shutil.copy2(sibling, command)
    work = str(root)
    _write_shortcut(desktop / "OpeNpaTh.lnk", str(installed), "", work)
    _write_shortcut(start_folder / "OpeNpaTh.lnk", str(installed), "", work)
    _write_shortcut(start_folder / "Uninstall OpeNpaTh.lnk", str(installed), "--uninstall", work)
    if command.is_file():
        _write_shortcut(start_folder / "OpeNpaTh Command.lnk",
                        os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"),
                        '/k "%s" help' % command, work)
    if registry:
        _register_uninstall(root, installed)
    return installed


def uninstall_windows_app(yes: bool = False) -> None:
    root, desktop, start_folder, registry = _windows_install_layout()
    if not yes:
        print("This removes OpeNpaTh from this Windows account.")
        try:
            typed = input("Type yes to uninstall: ")
        except EOFError:
            typed = ""
        if typed.strip().lower() != "yes":
            print("Not uninstalled.")
            return
    for link in (desktop / "OpeNpaTh.lnk",
                 start_folder / "OpeNpaTh.lnk",
                 start_folder / "Uninstall OpeNpaTh.lnk",
                 start_folder / "OpeNpaTh Command.lnk"):
        try:
            link.unlink()
        except OSError:
            pass
    try:
        start_folder.rmdir()
    except OSError:
        pass
    if registry:
        _remove_uninstall_key()
    # The running exe cannot delete its own file. A helper waits, then removes the folder.
    bat = Path(tempfile.gettempdir()) / "openpath-uninstall.bat"
    pid = os.getpid()
    bat.write_text(
        "@echo off\r\n"
        ":wait\r\n"
        'tasklist /FI "PID eq %s" | find "%s" >nul\r\n' % (pid, pid) +
        "if not errorlevel 1 (\r\n"
        "  ping 127.0.0.1 -n 2 >nul\r\n"
        "  goto wait\r\n"
        ")\r\n"
        "set N=0\r\n"
        ":wipe\r\n"
        "set /a N+=1\r\n"
        'rmdir /s /q "%s"\r\n' % root +
        'if exist "%s" if %%N%% lss 20 (\r\n' % root +
        "  ping 127.0.0.1 -n 2 >nul\r\n"
        "  goto wipe\r\n"
        ")\r\n"
        'del "%~f0"\r\n',
        encoding="utf-8",
    )
    subprocess.Popen(["cmd", "/c", str(bat)], creationflags=0x08000000, close_fds=True)
    print("OpeNpaTh was removed from the Start Menu, desktop, and installed apps list.")


def _maybe_install_windows() -> bool:
    """A double-click with no arguments installs, then opens the installed copy.

    Returns True when this process should stop because the installed copy took over,
    or because uninstall finished.
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False
    if os.environ.get("OPENPATH_NO_INSTALL"):
        return False
    argv = sys.argv[1:]
    if argv[:1] == ["--uninstall"]:
        uninstall_windows_app(yes=("--yes" in argv))
        return True
    if argv:
        return False
    source = Path(sys.executable).resolve()
    root, _desktop, _start, _registry = _windows_install_layout()
    installed = (root / "OpeNpaTh.exe").resolve()
    if os.path.normcase(str(source)) == os.path.normcase(str(installed)):
        return False
    print("\nInstalling OpeNpaTh for this Windows account...")
    try:
        target = install_windows_app(source)
    except OSError as exc:
        sys.stderr.write(f"\n[OpenPath] Could not install: {exc}\n")
        _hold_frozen_window()
        sys.exit(1)
    print(f"Installed to {target.parent}")
    print("Shortcuts are on the desktop and in the Start Menu.")
    subprocess.Popen([str(target)], cwd=str(target.parent), creationflags=0x00000210, close_fds=True)
    return True


def main() -> None:
    if _maybe_install_windows():
        return
    ap = argparse.ArgumentParser(description="OpenPath — local DevOps automation runner & AI workspace gateway")
    ap.add_argument("--host", default=os.environ.get("OPENPATH_HOST", "127.0.0.1"),
                    help="Bind address (default 127.0.0.1 — tunnels connect locally, keep it that way)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("OPENPATH_PORT", "8000")))
    ap.add_argument("--workspace", default=os.environ.get("OPENPATH_WORKSPACE"),
                    help="Workspace (jail) folder to use")
    ap.add_argument("--mode", choices=MODES, help="Execution mode to start in")
    ap.add_argument("--tunnel", choices=["none", "cloudflare", "ngrok", "both"],
                    help="Start a tunnel automatically after boot")
    ap.add_argument("--rotate-token", action="store_true", help="Generate a fresh Bearer token on start")
    ap.add_argument("--open", action="store_true", help="Open the dashboard in your browser")
    ap.add_argument("--no-open", action="store_true", help="Do not open a browser window")
    args = ap.parse_args()
    if args.no_open:
        args.open = False
    elif getattr(sys, "frozen", False) and os.environ.get("OPENPATH_NO_OPEN") != "1":
        args.open = True
    CLI_OVERRIDES.update({"workspace": args.workspace, "mode": args.mode, "tunnel": args.tunnel,
                          "rotate_token": args.rotate_token})
    if not _port_free(args.host, args.port):
        if _openpath_at(args.port):
            url = f"http://127.0.0.1:{args.port}"
            print(f"\n[OpenPath] Already running at {url}")
            if args.open:
                webbrowser.open(url)
            return
        if getattr(sys, "frozen", False):
            found = None
            for candidate in range(args.port + 1, args.port + 21):
                if _port_free(args.host, candidate):
                    found = candidate
                    break
            if found is None:
                sys.stderr.write(f"\n[OpenPath] Ports {args.port}–{args.port + 20} are in use.\n")
                _hold_frozen_window()
                sys.exit(2)
            print(f"\n[OpenPath] Port {args.port} is in use. Opening on {found} instead.")
            args.port = found
        else:
            sys.stderr.write(f"\n[OpenPath] Port {args.port} on {args.host} is already in use. "
                             f"Stop the other program or run: python server.py --port {args.port + 1}\n\n")
            sys.exit(2)
    NET["host"], NET["port"] = args.host, args.port
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"[OpenPath] WARNING: binding to {args.host}. The Bearer API becomes reachable on your network. "
              "The dashboard still only works from this machine.")
    url = f"http://127.0.0.1:{args.port}"
    print("\n  ┌─ OpenPath v%s ─ Local DevOps Runner & AI Workspace Gateway" % VERSION)
    print(f"  │  Dashboard : {url}")
    print(f"  │  Workspace : {args.workspace or '(from openpath_config.json)'}")
    print(f"  │  Data dir  : {DATA_DIR}")
    print("  │  Emergency : Ctrl+Shift+K in the dashboard = MASTER STOP & CRUSH")
    print("  └─ Press Ctrl+C to stop (all managed processes and tunnels are terminated)\n")
    if args.open:
        threading.Timer(1.3, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"\n[OpenPath] {type(exc).__name__}: {exc}\n")
        _hold_frozen_window()
        raise
