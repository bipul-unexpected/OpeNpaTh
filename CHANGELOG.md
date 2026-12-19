# Changelog

## Unreleased

- `docs/AI-AGENTS.md`: a complete guide for AI agents (connection, SDK, HTTP API, approvals, rules, workflows, error codes).
- `op up`, `op prompt`, the server banner and `connection.md` all show the agent guide link next to the endpoint and API key, as a paste-ready prompt.
- `op up` establishes a tunnel by default (Cloudflare named if a tunnel token is saved, ngrok if an authtoken is saved, otherwise a Cloudflare quick tunnel) and prints the public endpoint, API key and the `Authorization: Bearer` header to copy into an AI agent. `--tunnel none` keeps it local. `start_openpath.sh` / `server.py` print the local endpoint and key in the terminal (never in the log file).
- `install.sh`: one-line Linux installer. Downloads `cloudflared` by default (`--no-tunnel` to skip). Installs git/python3/venv/pip through apt, dnf, yum, pacman, zypper or apk, clones the repository into `~/OpeNpaTh`, builds `.venv`, puts `op` in `~/.local/bin`, adds a desktop entry, optionally installs cloudflared, and starts the dashboard.
  `curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash`

## 1.3.0 — 2026-12-11

- Browse opens the system folder window (File Explorer, Finder, or zenity/kdialog).
- One folder each can be a folder you pick per agent, on Home and on the agent card.
- Activity can show every agent or one agent, on Home and on the Agents screen.
- Full access is an operator switch. The folder fence opens for this account. Disk-wipe commands and OpenPath's own files stay protected.
- Windows can restart the dashboard as Administrator. macOS and Linux use the account that started the process, or sudo.
- `packaging/build.py` builds `OpeNpaTh.exe` on Windows, `OpeNpaTh.app` on macOS, and a Linux binary from a clone. Each system builds only its own app.
- A double-clicked `OpeNpaTh.exe` installs for the Windows account (desktop shortcut, Start Menu, Settings → Apps) and then opens the dashboard. No administrator password. Uninstall is in the Start Menu.

## 1.2.0 — 2026-12-11

- Home is the first screen: one folder, Start, Stop, and a plain-language step feed. Advanced keeps the previous dashboard.
- New installs default to Full Autonomous. Start switches the selected project to Full Autonomous.
- Projects with 1–100 agents. Each agent has its own folder jail and its own token. They share `goal.md` (read-only for agents once set) and a message board.
- Optional local runner for any OpenAI-compatible endpoint (OpenAI, Grok, or a custom base URL). The key stays in `openpath_config.json`.
- SDK: `goal()`, `say()`, `inbox()`.

## 1.0.0 — 2026-10-31

First complete release.

### Backend (`server.py`)
- FastAPI + Uvicorn + psutil engine with JSON config (`openpath_config.json`) and SQLite audit (`openpath_audit.db`).
- Workspace Path Jail with realpath confinement, protected patterns, `.git` and internal-file protection.
- CRUD: read / write / patch (multi-block) / delete / list / tree (.gitignore-aware) / batch (atomic) / mkdir / stat.
- Execution modes FULL_AUTO / SMART_HYBRID / MANUAL_APPROVAL with smart whitelist and approval queue (edit-before-approve, whitelist-on-approve, reject, expiry).
- Terminal runner with CI non-interactive env, PowerShell/CMD/bash/sh/WSL, timeouts, async tasks, background daemons with live CPU/RAM/ports.
- Safety Shield hard blacklist, custom blocked patterns and command path guard.
- Tunnel manager: Cloudflare Quick + Named, Ngrok (log + 4040 API), custom URL, simultaneous failover, auto-reconnect, installers, heartbeat latency.
- Git Time Machine with session / batch auto-snapshots, rollback with safety refs, prune.
- MASTER STOP & CRUSH 5-stage lockdown + rearm.
- Live `connection.md` generator and SDK injection.
- Local-only dashboard API (loopback + no proxy headers + per-process UI key) and rate-limited Bearer auth.

### Dashboard (`index.html`)
- Unified 5 designs into Dashboard, Activity & Audit, Connection Studio and Settings.
- Collapsed-by-default cards with smooth expansion and Expand/Collapse All.
- 9 Liquid Glass popups, universal `[?]` tooltips, live terminal drawer, diff viewer (unified/split), keyboard shortcuts.

### SDK (`openpath_client.py`)
- Zero-dependency client with failover, async command polling, approval polling and full CRUD/exec/git surface.
