Act as a Principal Full-Stack Systems Architect and UI/UX Engineer. Build the complete, production-ready version of **OpenPath** — a Self-Hosted Local DevOps Automation Runner & Authenticated Workspace Gateway.

I am providing 5 HTML UI design files (`1.html`, `2.html`, `3.html`, `4.html`, `5.html`). Your task is to unify these 5 UI files and wire every single view, collapsible card, centered mini-popup modal, `[?]` hover tooltip, setting toggle, and terminal stream to a real, 100% functional Python FastAPI backend (`server.py`). 

Do NOT use mock data, placeholder functions, or stripped-down local-only stubs. Every feature listed below must work with real system execution, real CLI tunnel processes, real Git checkpoints, and real file-system operations.

---

### 1. UI/UX ARCHITECTURE & DESIGN RULES (FROM `1.html` – `5.html`)

#### A. Apple Liquid Glass + Claude Desktop Warm Dark Theme
Preserve and unify the exact visual aesthetic across all screens:
- **Canvas & Surfaces**: Deep Obsidian `#141310` / `#191815` background with subtle warm ambient radial glows (`#D97757` terracotta and `#86D8A2` sage) behind translucent frosted panels (`rgba(33, 31, 28, 0.58)` with `backdrop-filter: blur(28px) saturate(165%)` and 1px specular glass borders).
- **Accents & Semantic Tokens**: Primary Terracotta `#D97757` / `#FFB59E`, Connected Sage `#86D8A2`, Warning Ochre `#FEB956`, Master Crush Crimson `#FFB4AB` / `#93000A`, Parchment Text `#E6E2DC`, and `Inter` + `JetBrains Mono` typography.

#### B. Progressive Disclosure: All Sections Collapsed by Default + Expandable
- **Minimalist Default State**: On the Main Dashboard and Settings pages, every section card MUST render in a **compact, collapsed summary state by default** showing only the essential live status (e.g., Folder Path + Lock Badge, Active Mode Pill, Active Tunnel Badge + Ping, Last Git Snapshot Time, Active Process Count).
- **1-Click Smooth Expansion**: Clicking a section header or its `[Expand ▾]` chevron smoothly expands the card (using CSS grid/height transitions) to reveal advanced logs, file trees, inline controls, and detailed metrics, with an `[Expand All / Collapse All]` quick toggle in the top bar.

#### C. Centered Liquid Glass Mini-Popups (Modals) for All Core Workflows
Every primary action must open a sleek, centered **Liquid Glass Mini-Popup Modal** (`backdrop-filter: blur(32px)`, dark backdrop overlay, `Esc` or outside-click to close) containing actual live data, plain-English step-by-step guidance, and action buttons:
1. **Workspace Folder & Jail Popup**: Opens when clicking the workspace pill; allows typing or browsing a folder path, shows real-time validation if the path exists, explains Path Jail security, and locks/unlocks the directory.
2. **Tunnel Launcher & Switcher Popup (Cloudflare + Ngrok)**: Opens when clicking the Tunnel card; lets the user start/stop **Cloudflare Quick Tunnel (Zero-Account Random URL)** or **Ngrok Tunnel**, configure an Ngrok Authtoken, or set a Custom URL, while showing live connection logs and latency.
3. **`connection.md` Onboarding Wizard Popup**: Opens when clicking "Connect AI"; displays a 3-step visual guide, live-injected tunnel URLs, Bearer token, and the ready-to-copy `OpenPathClient` Python SDK with `[Copy connection.md]` and `[Download .md]` buttons.
4. **Pending Approval & Code Diff Inspector Popup**: Automatically pops up (or opens on click) when a task is queued in `MANUAL_APPROVAL` or `SMART_HYBRID` mode; shows the exact command (editable before running) or a Before/After file diff preview, with `[Approve & Run]`, `[Whitelist Command]`, and `[Reject]` buttons.
5. **Git Time Machine & Rollback Popup**: Shows recent automatic snapshots, changed files list, `[Create Snapshot Now]`, and `[1-Click Rollback Workspace]`.
6. **Master Stop & Crush Lockdown Popup**: Appears when triggering `MASTER STOP & CRUSH` (`Ctrl+Shift+K`); displays the real-time 5-stage shutdown checklist (processes killed, tunnels severed, token rotated, queue purged, workspace locked) and a `[Rearm System]` button.

#### D. Universal `[?]` Hover Tooltip System Across the Entire App
- Every section header, mode switch, permission toggle, tunnel button, and settings row MUST include a circular glass `[?]` help icon.
- Hovering over any `[?]` icon displays a floating Liquid Glass popover card explaining:
  1. **What this feature does** in simple, beginner-friendly English.
  2. **How to use it** (and any security or workflow tips).
- Ensure tooltips are positioned dynamically so they never clip off-screen.

#### E. Unified Multi-View Navigation (`1.html` to `5.html` Integration)
Combine all 5 HTML designs into a seamless single-page application shell with top navigation tabs:
1. **Dashboard View** (Minimalist collapsed overview + quick action triggers + collapsible live terminal drawer)
2. **Activity, Audit Logs & Code Diff Inspector View** (Searchable event table, filter pills, full stdout/stderr inspector)
3. **Full Settings & Configuration View** (All 6 configuration categories in clean collapsible glass sections)

---

### 2. COMPLETE BACKEND ENGINE & REAL WORKING LOGIC (`server.py`)

Build the backend in Python using **FastAPI**, **Uvicorn**, **psutil**, and persistent JSON/SQLite state (`openpath_config.json` & `openpath_audit.db`).

#### A. Workspace Path Jail & Granular CRUD Engine
- **Strict Path Resolution**: Validate every incoming path with `os.path.realpath()` so all operations are strictly confined inside `STATE["workspace"]`. Block `../` traversal, symlink escapes, and absolute paths outside the root.
- **Granular Permission Switches**: Enforce individual boolean flags (`allow_read`, `allow_write`, `allow_patch`, `allow_delete`, `allow_exec`) configurable from the Settings UI.
- **Full CRUD + Batch Scaffolding**:
  - `read`: Read file content (with configurable byte cap, default 2MB).
  - `write`: Create or overwrite file and auto-create parent directories.
  - `patch`: Replace specific search blocks inside existing files.
  - `delete`: Delete files or directories (blocking deletion of the workspace root itself).
  - `list` / `tree`: Return `.gitignore`-aware directory structure excluding `.git`, `node_modules`, `.venv`, `__pycache__`, `dist`, `build`.
  - `batch`: Create/update multiple files in one atomic request.
- **Live Diff Generator**: When a `write` or `patch` request arrives in `MANUAL_APPROVAL` mode, compute a unified `difflib` diff against the existing file so the UI popup displays exact red/green line changes before approval.

#### B. 3-Way Execution Mode & Smart Whitelist
- `FULL_AUTO`: Immediately executes all permitted terminal commands and CRUD operations with zero wait, returning `stdout`, `stderr`, and `exit_code` synchronously.
- `SMART_HYBRID`: Auto-executes `read`, `list`, `write`, `patch`, and whitelisted safe commands (`ls`, `dir`, `git status`, `node -v`, `python --version`, `echo`), while queueing `delete` and non-whitelisted terminal commands for user approval.
- `MANUAL_APPROVAL`: Places all write/patch/delete/exec tasks into `PENDING` queue (`task_id`) until approved, edited, or rejected in the UI popup.

#### C. Unrestricted Terminal & Background Daemon Runner
- Execute commands inside the workspace using `subprocess.Popen` / `subprocess.run`.
- Inject `CI=true` and `NO_COLOR=1` into environment variables so interactive CLI installers (`npx`, `npm`, `pip`, `git`) never freeze waiting for keyboard input.
- Support configurable shell selection (`powershell`, `cmd`, `bash`, `sh`, `wsl`) and configurable timeout (default 120s).
- **Background Daemons (`background=True`)**: Spawn long-running dev servers (`npm run dev`, `python manage.py runserver`), stream their live `stdout`/`stderr` into the log buffer via a background reader thread, track their PIDs/CPU/RAM via `psutil`, and allow killing individual PIDs from the UI or SDK.
- **Safety Shield Blacklist**: Intercept and block catastrophic OS-level commands (`rm -rf /`, `mkfs`, `format`, `shutdown`, `reboot`, `reg delete`) even in `FULL_AUTO` mode, while allowing custom blocked patterns in Settings.

#### D. Real Dual Tunnel Manager (Cloudflare Zero-Account + Ngrok + Custom)
- **Cloudflare Quick Tunnel (No Account Needed)**: Spawn `cloudflared tunnel --url http://127.0.0.1:8000` as a managed background process, parse `stdout`/`stderr` in real time using regex `https://[a-zA-Z0-9-]+\.trycloudflare\.com` to capture the random public URL immediately, and store it in state.
- **Ngrok Tunnel**: Spawn `ngrok http 8000` (supporting optional Ngrok authtoken configuration via `ngrok config add-authtoken` from Settings), scrape the public `https://*.ngrok-free.app` or `*.ngrok.io` URL from either stdout or Ngrok's local inspection API (`http://127.0.0.1:4040/api/tunnels`).
- **Simultaneous / Failover & Custom URL Mode**: Allow running both tunnels at once (Primary + Fallback URL) or setting a manual public tunnel URL. Check binary availability (`shutil.which("cloudflared")`, `shutil.which("ngrok")`) and provide clear 1-click install instructions in the Tunnel Popup if a binary is missing.

#### E. Git Time Machine (Auto-Snapshot & 1-Click Rollback)
- Provide endpoints `/api/git/status`, `/api/git/snapshot`, and `/api/git/rollback`.
- Before an AI session starts (or on 1-click from the UI), automatically initialize a local Git repo in the workspace if not present (`git init`) and create a timestamped snapshot commit (`git add -A && git commit -m "OpenPath Pre-AI Snapshot"`).
- Allow 1-click rollback (`git reset --hard <commit>` and `git clean -fd`) from the Git Popup to undo broken AI changes instantly.

#### F. Master Stop & Crush Switch (`POST /api/system/crush` & `Ctrl+Shift+K`)
Execute a 5-stage emergency lockdown in <100ms:
1. Recursively kill all active background daemon processes and child process trees using `psutil`.
2. Terminate active `cloudflared` and `ngrok` tunnel processes immediately.
3. Rotate the cryptographic `Bearer` token (`secrets.token_hex(20)`) to invalidate any active remote AI scripts.
4. Purge all pending tasks in the approval queue.
5. Switch mode to `MANUAL_APPROVAL`, lock the workspace, and return the 5-stage execution report for the Crush Lockdown Popup.

#### G. Dynamic `connection.md` Generator & Zero-Dependency Python SDK
- Endpoint: `GET /api/connection-md`
- Dynamically populate `connection.md` with the live Primary Tunnel URL (Cloudflare), Fallback Tunnel URL (Ngrok), Localhost URL, current Bearer Token, OS/Shell details, and active permission mode.
- Embed the complete, zero-dependency `OpenPathClient` Python class (using only Python standard library `urllib.request`, `urllib.error`, `json`, `time`) with automatic failover between Primary and Fallback URLs, `ngrok-skip-browser-warning: true` header, automatic polling for pending tasks, and full methods:
  - `handshake()`, `run_command(cmd, cwd=".", background=False)`, `write_file(path, content)`, `read_file(path)`, `patch_file(path, search, replace)`, `batch_write(files_dict)`, `delete_path(path)`, `list_dir(path=".")`, `git_snapshot(message)`, `kill_pid(pid)`.

---

### 3. REQUIRED API ENDPOINTS SPECIFICATION

Ensure `server.py` implements and wires all of the following endpoints:
- `GET /` -> Serves the unified `index.html` application.
- `GET /api/handshake` (Bearer Auth) -> Returns OS, shell, workspace tree summary, mode, and active tunnel URLs.
- `POST /api/exec` (Bearer Auth) -> Runs sync or background terminal commands (with optional inline command editing before approval).
- `POST /api/crud` (Bearer Auth) -> Runs `read`, `write`, `patch`, `delete`, `list`, `batch`.
- `GET /api/tasks/{task_id}` (Bearer Auth) -> Polls status/result of queued approval tasks.
- `POST /api/exec/kill/{pid}` (Bearer Auth / Local UI) -> Terminates a specific background process tree.
- `GET /api/state` (Local UI) -> Returns real-time incremental logs (`cursor`), active processes with CPU/RAM, pending tasks with diffs, tunnel status, git status, and current settings.
- `POST /api/config/update` (Local UI) -> Updates workspace path, execution mode, granular CRUD switches, shell, timeout, whitelist, and blacklist, saving to `openpath_config.json`.
- `POST /api/tunnel/control` (Local UI) -> Starts/stops Cloudflare or Ngrok tunnels, saves Ngrok authtoken, or sets custom URL.
- `POST /api/tasks/{task_id}/approve` & `/reject` (Local UI) -> Approves (with optional edited command/content) or rejects a pending task.
- `POST /api/git/snapshot` & `/api/git/rollback` (Local UI) -> Creates or restores a Git checkpoint.
- `POST /api/system/rotate-token` & `POST /api/system/crush` (Local UI) -> Rotates token or executes the 5-stage Master Stop & Crush lockdown.
- `GET /api/connection-md` (Local UI) -> Returns the live-populated `connection.md` file.

---

### 4. DELIVERABLES & CODE QUALITY REQUIREMENTS

1. **No Truncation or Placeholders**: Write 100% of the code for `server.py` and the unified `index.html` (integrating `1.html`, `2.html`, `3.html`, `4.html`, and `5.html`). Never write `// ... rest of code` or `# TODO`.
2. **Self-Contained Setup**: Provide a `requirements.txt` (`fastapi`, `uvicorn`, `psutil`, `pydantic`) and a 1-click startup script (`start_openpath.bat` for Windows and `start_openpath.sh` for Linux/macOS) that checks for Python dependencies, checks for `cloudflared`/`ngrok`, and launches the server.

### ATTACHED UI FILES TO INTEGRATE:
[ATTACH OR PASTE 1.html, 2.html, 3.html, 4.html, AND 5.html HERE]