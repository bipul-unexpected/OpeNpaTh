# OpenPath

**Self-Hosted Local DevOps Automation Runner & Authenticated Workspace Gateway**

OpenPath lets a remote AI assistant (Claude, ChatGPT, Grok, Cursor or your own Python agent) **run terminal commands and create / read / edit / delete files inside one folder on your computer**. It runs over an authenticated HTTPS tunnel, and you stay in control the whole time: a path jail, granular permissions, three approval modes, a live code-diff inspector, a Git time machine and a red **MASTER STOP & CRUSH** button.

It's one Python file (`server.py`, FastAPI) plus one HTML file (`index.html`), with no build step and no database server.

![Dashboard](docs/screenshots/dashboard.png)

---

## Table of contents

1. [What you get](#1-what-you-get)
2. [Quick start](#2-quick-start)
3. [Connect your AI in 3 steps](#3-connect-your-ai-in-3-steps)
4. [Dashboard tour](#4-dashboard-tour)
5. [Execution modes](#5-execution-modes)
6. [Security model](#6-security-model)
7. [Tunnels: Cloudflare, Ngrok, Custom](#7-tunnels-cloudflare-ngrok-custom)
8. [Git Time Machine](#8-git-time-machine)
9. [MASTER STOP & CRUSH](#9-master-stop--crush)
10. [Python SDK (`openpath_client.py`)](#10-python-sdk-openpath_clientpy)
11. [HTTP API reference](#11-http-api-reference)
12. [Configuration reference](#12-configuration-reference)
13. [Command-line flags & environment variables](#13-command-line-flags--environment-variables)
14. [Project structure](#14-project-structure)
15. [Testing](#15-testing)
16. [Troubleshooting & FAQ](#16-troubleshooting--faq)
17. [How the 5 designs were unified](#17-how-the-5-designs-were-unified)
18. [License](#18-license)
19. [Build your own application](#19-build-your-own-application)
20. [Command line](#20-command-line)

---

## 1. What you get

| Area | What it does |
| --- | --- |
| **Workspace Path Jail** | Every path is resolved with `os.path.realpath()` and must stay inside the chosen folder. `../` traversal, absolute paths elsewhere, symlink escapes, `.git/` writes, protected secrets and OpenPath's own files are refused with **403**. |
| **Granular permissions** | Five switches: `allow_read`, `allow_write`, `allow_patch`, `allow_delete`, `allow_exec`. Presets: *Full Autonomous Builder*, *Read-Only Code Auditor*, *Custom Guarded Rules*. |
| **Full CRUD** | `read` (2 MB cap, binary → base64), `write` (atomic, auto-creates folders), `patch` (exact search/replace blocks, ambiguity detection), `delete`, `list`, `tree` (.gitignore-aware via `git ls-files`), `batch` (atomic multi-file write with rollback), `mkdir`, `stat`. |
| **3-way execution modes** | `FULL_AUTO`, `SMART_HYBRID` (auto-runs safe things plus a whitelist; queues deletes and other commands), `MANUAL_APPROVAL` (queues every change). |
| **Approval & Diff Inspector** | A popup with the exact command (editable) or a red/green unified or split diff (content editable before approval). Buttons: **Approve & Run**, **Approve + Whitelist**, **Reject**. |
| **Terminal runner** | `subprocess.Popen` with `CI=true`, `NO_COLOR=1`, `GIT_TERMINAL_PROMPT=0`, `npm_config_yes=true`… and stdin closed, so nothing waits for keyboard input. Shells: PowerShell, CMD, bash, sh, WSL. Configurable timeout (default 120 s). |
| **Background daemons** | `background=True` starts dev servers and watchers. Output is streamed live; PID, CPU, RAM and listening ports come from `psutil`; you can kill a whole process tree. |
| **Safety Shield** | Hard blacklist (`rm -rf /`, `mkfs`, `format C:`, `shutdown`, `reboot`, `reg delete`, `diskpart`, `dd of=/dev/sda`, fork bombs…) that applies even in FULL_AUTO, plus your own blocked patterns and a command path guard. |
| **Dual tunnels** | Cloudflare **Quick Tunnel** (no account; URL parsed from `cloudflared` output), Cloudflare **Named Tunnel**, **Ngrok** (URL from logfmt output or the `127.0.0.1:4040` API), **Custom URL**. They can run simultaneously as PRIMARY + FALLBACK, with auto-reconnect and 1-click installers. |
| **Git Time Machine** | Automatic snapshots (per session or before every AI write batch), 1-click rollback (`git reset --hard` + `git clean -fd`), and a hidden **safety point** before every rollback so a rollback can itself be undone. |
| **MASTER STOP & CRUSH** | `Ctrl+Shift+K` runs a 5-stage lockdown in under 100 ms (about 1–2 ms in tests): kill all processes, sever tunnels, rotate the token, purge the queue, lock the workspace and force manual mode. |
| **connection.md generator** | A live Markdown file for your AI containing URLs, Bearer token, OS/shell, mode, permissions, rules, the API reference and the complete SDK with values filled in. |
| **Zero-dependency SDK** | `OpenPathClient` uses only the standard library (`urllib`, `json`, `time`). It fails over automatically, polls approvals, and runs long commands asynchronously so they avoid Cloudflare's ~100 s request limit. |
| **Audit log** | Every event goes into SQLite `openpath_audit.db`, which you can search, filter and export (CSV / JSON). The inspector shows stdout/stderr, diffs and the raw JSON, plus a **Re-check vs current rules** button. |
| **UI** | Apple Liquid Glass × Claude Desktop warm-dark theme. Every card starts collapsed and expands smoothly, every workflow has a centered glass popup, and every section has a `[?]` tooltip in plain English. |

---

## 2. Quick start

### Requirements

* **Python 3.9+** (3.11+ recommended)
* **Git** (for the Time Machine): <https://git-scm.com/downloads>
* **cloudflared** and/or **ngrok** (optional, needed for remote AIs; installable from the dashboard)

### Windows

```bat
:: double-click start_openpath.bat   — or —
start_openpath.bat --workspace "D:\Projects\AI_Workspace"
```

### macOS / Linux

```bash
chmod +x start_openpath.sh
./start_openpath.sh --workspace ~/Projects/my-app
```

The launcher:

1. Checks for Python 3.9+.
2. Creates `.venv` and installs `requirements.txt` if needed.
3. Checks for `cloudflared`, `ngrok` and `git` and prints install hints.
4. Starts the server and opens **<http://127.0.0.1:8000>**.

### Linux one-line install (any distro)

Copy and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash
```

That installs `git`, `python3`, `python3-venv` and `pip` with your distro's package manager (apt, dnf, yum, pacman, zypper or apk), downloads `cloudflared`, clones this repository into `~/OpeNpaTh`, builds `.venv`, puts the `op` command in `~/.local/bin`, adds a desktop entry, starts the dashboard with a Cloudflare tunnel and prints the public endpoint plus the API key to copy into an AI agent.

Extra switches go after `bash -s --`:

```bash
# open the folder fence for this account, then start
curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash -s -- --full-access

# no tunnel, install only, do not start
curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash -s -- --no-tunnel --no-start

# pick folders
curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash -s -- --dir ~/apps/OpeNpaTh --bin-dir ~/.local/bin
```

`op up` starts a tunnel automatically: the Cloudflare named tunnel when a tunnel token is saved, ngrok when an ngrok authtoken is saved, otherwise a Cloudflare quick tunnel. Add `--tunnel none` to keep it local.

Then:

```bash
op up --open     # start the dashboard
op status        # mode, folder, access
op down          # stop
```

If `~/.local/bin` was not on PATH, the installer adds it to `.bashrc`, `.zshrc` or `.profile`; open a new terminal once. `--uninstall` stops the server and removes the install folder, `op` and the desktop entry (your workspace is untouched).

### Manual

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python server.py --open
```

On first start OpenPath creates `openpath_config.json` (settings and Bearer token) and `openpath_audit.db` next to `server.py`. The default workspace is `~/OpenPath_Workspace`. A new install starts in **Full Autonomous**. A saved older mode is left as it is until you click Start.

### Home

The dashboard opens on Home. The folder line is already filled in. **Browse** opens this computer's folder window (File Explorer, Finder, or the desktop's folder dialog). **Start** switches that project to Full Autonomous, starts a Cloudflare quick tunnel when `cloudflared` is installed, and copies one connection block: the public link and the token together. Paste that block into ChatGPT, Grok, Claude or Cursor. The step list under the button is the live feed. **All** shows every agent. A name shows only that agent. The same split is on the Agents screen. **Stop** runs Master Stop & Crush. **Advanced** opens the existing Dashboard, Activity, Connection Studio and Settings. The first visit shows a short pointer on Start, then on the copied connection; it is stored in the browser and does not show again.

**One folder each** adds a Browse row per agent. An empty row becomes `agents/agent-N` inside the project. **Full access** removes the folder fence for this account. Drive roots, system folders, disk-wipe commands, and OpenPath's own config stay protected. On Windows, **Run as Administrator** restarts the dashboard elevated. On macOS and Linux, start with `sudo` if a folder denies access.

### Agent lanes

**Agent** is a project: a name, a folder, one `goal.md`, and from 1 to 100 agents. You type the goal, or click **Let the AI write it**. With a provider key, OpenPath drafts it. Without a key, that request is included in the connection block so the connected AI writes `goal.md` once. After the goal is set, agent writes to `goal.md` are refused. The dashboard is how you change it.

Add agents into the same project folder, or one folder each. Each agent has its own token and its own folder jail. A client cannot switch folders by sending a different name header. Agents share one message board (`say` / `inbox`). Home lists every project.

**Run on this PC** uses an OpenAI-compatible endpoint: OpenAI (`https://api.openai.com/v1`), Grok (`https://api.x.ai/v1`), or a base URL you type. The key stays in `openpath_config.json` on this machine, is masked in the UI, and is never copied into the connection block or `goal.md`. Four agents run at once by default; the rest wait. Each agent stops after its step budget (20 by default).

> **Install the tunnel binaries**
> * Cloudflare (no account): `winget install --id Cloudflare.cloudflared` · `brew install cloudflared` · Linux: the **Run installer** button downloads it to `~/.local/bin` without sudo.
> * Ngrok: `winget install --id Ngrok.Ngrok` · `brew install ngrok` · Linux: **Run installer** · then paste your free authtoken from <https://dashboard.ngrok.com>.

---

## 3. Connect your AI in 3 steps

![Connect wizard](docs/screenshots/connect.png)

1. **Open a tunnel.** Click the **Dual Public Tunnels** card → **Manage** → **Start** on Cloudflare. In a few seconds a URL like `https://brave-otter.trycloudflare.com` appears.
2. **Copy `connection.md`.** Click **Connect AI** → **Copy connection.md** (or **Download .md**). The file contains your live URLs, token, rules and the full Python client.
3. **Paste it into your AI** together with your task, for example:

   > You can work directly in my local project through OpenPath. Read the connection.md below, copy the OpenPathClient class into your Python sandbox, call `handshake()` first, then help me add a login page. Snapshot with `git_snapshot()` before large changes.

The same instructions are public for any AI: [`docs/AI-AGENTS.md`](docs/AI-AGENTS.md)
(<https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/docs/AI-AGENTS.md>).
`op up` prints that link with your endpoint and API key as a paste-ready prompt, every time it runs.

The AI then runs code like:

```python
op = OpenPathClient(agent="Claude")
op.handshake()
op.git_snapshot("before login page")
op.write_file("src/login.tsx", "...")
print(op.run_command("npm run build")["stdout"])
```

Its name appears in the top bar ("Connected: Claude · 12 req"), and every action shows up in the Activity view.

> The AI's code environment must be able to make **outbound HTTPS requests**. Sandboxes without internet access cannot reach your tunnel.

---

## 4. Dashboard tour

The single-page app combines all 5 designs into **4 tabs** plus a terminal drawer and 9 popups.

| Tab | Contents |
| --- | --- |
| **Dashboard** | Collapsed summary cards: Workspace Jail (path, lock badge, 5 permission switches, live tree with `~ MOD` / `+ NEW` badges), Git Time Machine, Host Telemetry, Pending Approvals, Live AI Action Stream, Background Processes, Execution Mode, Dual Public Tunnels, Connect AI, Safety Shield. **Expand All / Collapse All** sits in the top bar. |
| **Activity & Audit** | Counters (Total / Passed / Violations / Errors / P99), search (`/`), filter pills (Terminal, File CRUD, Approvals, Blocked, Errors, System), CSV/JSON export, an event table and a deep inspector (stdout, stderr, diff, raw JSON, *Re-check vs current rules*, *Block this command*). |
| **Connection Studio** | Included tunnels, Bearer token (show / copy / regenerate), AI operating preset, compatibility notes, telemetry heartbeat, plus a live `connection.md` / `openpath_client.py` editor with Self-Test Ping, Copy and Download. |
| **Settings** | Six collapsible sections: ① Workspace Jail & Hard Safeguards ② Execution Mode & Permissions ③ Execution Engine & Shell ④ Dual Tunnel Binaries & Authentication ⑤ Git Auto-Checkpointing ⑥ Security, Tokens & Telemetry. A sticky **Save & Reload Engine Config** bar sits at the bottom. |

**Popups (centered Liquid Glass, `Esc` or outside-click closes):** Workspace & Jail (path input, live validation, folder browser, lock) · Tunnel Launcher & Switcher · Connect AI wizard · Pending Approval & Diff Inspector (opens automatically when a task is queued) · Git Time Machine & Rollback · Master Stop & Crush · file/process output viewer · binary picker · confirm dialog.

**Tooltips:** every `[?]` explains *what it does* and *how to use it*, and repositions itself so it never goes off-screen.

**Keyboard shortcuts**

| Keys | Action |
| --- | --- |
| `Ctrl+Shift+K` | MASTER STOP & CRUSH (works everywhere) |
| `Ctrl+Enter` | Approve & Run (in the approval popup) |
| `Esc` | Close the top-most popup |
| `Ctrl+\`` | Toggle the terminal drawer (Dashboard) |
| `/` | Focus audit search (Activity) |
| `↑ / ↓` | Command history in the terminal input |

![Approval & Diff Inspector](docs/screenshots/approval-diff.png)

More screenshots (all from the running app): [expanded dashboard](docs/screenshots/dashboard-expanded.png) · [terminal drawer](docs/screenshots/terminal.png) · [activity & audit](docs/screenshots/activity.png) · [connection studio](docs/screenshots/studio.png) · [settings](docs/screenshots/settings.png) · [git time machine](docs/screenshots/git.png) · [tunnels](docs/screenshots/tunnels.png)

---

## 5. Execution modes

| Operation | FULL_AUTO | SMART_HYBRID (default) | MANUAL_APPROVAL |
| --- | :---: | :---: | :---: |
| `read`, `list`, `tree`, `stat` | ✅ run | ✅ run | ✅ run |
| `write`, `mkdir`, `batch` | ✅ run | ✅ run | ⏸ approval |
| `patch` | ✅ run | ✅ run | ⏸ approval |
| `delete` | ✅ run | ⏸ approval | ⏸ approval |
| Whitelisted command (`git status`, `ls`, `node -v`, `echo` …) | ✅ run | ✅ run | ⏸ approval |
| Any other command / daemon | ✅ run | ⏸ approval | ⏸ approval |
| Hard-blacklisted command | ⛔ 403 | ⛔ 403 | ⛔ 403 |
| Path outside the jail | ⛔ 403 | ⛔ 403 | ⛔ 403 |

* A whitelist entry matches the exact command, or the command followed by arguments. Anything chained (`&&`, `;`, `|`, `>`, `$( )`, backticks, parentheses) **never** counts as whitelisted.
* Queued requests return `{"status": "PENDING", "task_id": "tsk_…"}`. The SDK polls `GET /api/tasks/{id}` automatically.
* Before approving you can **edit the command or file content**. Edits are re-checked against the blacklist and the jail.
* Queued tasks expire after `approval_timeout` (default 1 h).
* Commands typed in the dashboard terminal run as the **operator**: no approval needed, but the blacklist still applies.

---

## 6. Security model

**Design goal:** give an AI real power inside one folder, keep everything else unreachable, and leave you with an instant kill switch.

| Layer | Details |
| --- | --- |
| **Local-only dashboard** | All settings and control endpoints accept a request only if it comes from `127.0.0.1`/`::1`, has a localhost `Host` header, has **no** proxy headers (`X-Forwarded-For`, `CF-Connecting-IP`, `ngrok-trace-id`…) **and** carries a per-process key embedded in `index.html`. Tunnelled traffic can never reach them, and other websites can't make your browser call them (CSRF / DNS rebinding protection). Through a tunnel, `GET /` shows only a "gateway online" page. |
| **Bearer token** | `op_live_` + `secrets.token_hex(20)`, compared in constant time. Repeated failures from one IP are rate-limited (429). You can rotate it at any time; it is also rotated by Crush and Rearm. |
| **Path Jail (file API)** | `realpath` + `commonpath` confinement on every path. Symlinks are resolved before the check. The workspace root can't be deleted. `.git/` can't be written. Protected patterns (`.env.production`, `id_rsa`, `*.pem`, `.git/config`, `secrets.yaml`, and your own) can't be read or written. OpenPath's config, token, DB and server files are always protected. Drive roots and system folders can't be chosen as the workspace. |
| **Permissions** | The five switches are enforced server-side on every call. |
| **Safety Shield** | 20 hard regex rules (always on), plus custom substring patterns. |
| **Command path guard** | Tokenises commands and blocks `../` escapes, other drives, absolute paths outside the jail, `~`, `$HOME`, `%USERPROFILE%`, … |
| **Non-interactive execution** | `stdin` is closed and the CI env is injected, so commands can't hang waiting for input; there's a timeout, and process trees are killed. |
| **Audit** | Every request, block, approval, tunnel change and config change is stored in SQLite. |
| **Kill switch** | MASTER STOP & CRUSH (section 9). |

### Honest limitations, please read

* **Shell commands are not a hard sandbox.** The file API jail is strict, but once you let an AI run commands, a determined command can still reach outside the folder (for example via a script it writes and then runs). The command path guard and blacklist are strong best-effort filters, not a security boundary. For untrusted AIs use **Strict Approval**, turn off `allow_exec`, or run OpenPath inside a **VM / container / separate OS user** with access only to the project.
* Anyone with your **tunnel URL plus token** can act within your rules. Treat `connection.md` like a password, don't post it publicly, and rotate the token after a session.
* The ngrok authtoken and Cloudflare tunnel token are stored in `openpath_config.json` (permissions `0600` on macOS/Linux). They are not encrypted.
* Git snapshots commit to the **current branch** of the workspace repository (as the spec requires) under the author `OpenPath <openpath@localhost>`. Use a dedicated branch if you don't want them in your history.

---

## 7. Tunnels: Cloudflare, Ngrok, Custom

![Tunnels](docs/screenshots/tunnels.png)

| Provider | How OpenPath runs it | URL detection |
| --- | --- | --- |
| **Cloudflare Quick Tunnel** (no account) | `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:<port>` | Regex `https://[a-z0-9-]+\.trycloudflare\.com` on the process output |
| **Cloudflare Named Tunnel** | `cloudflared tunnel --no-autoupdate run` with `TUNNEL_TOKEN` env | Your configured public hostname; goes online on "Registered tunnel connection" |
| **Ngrok** | `ngrok http 127.0.0.1:<port> --log stdout --log-format logfmt` with `NGROK_AUTHTOKEN` env | `url=https://…ngrok-free.app` in the log, **or** polling `http://127.0.0.1:4040/api/tunnels` |
| **Custom URL** | nothing is started; use your own reverse proxy or VPS | Advertised as given |

* **Run simultaneous:** both tunnels stay up. The first online URL becomes PRIMARY, the next FALLBACK, and the SDK fails over on 502/503/521/522/523/530, ngrok-offline errors or connection errors. It never retries after a timeout, so commands can't run twice.
* **Auto-reconnect:** if a tunnel process dies it is restarted up to 5 times with exponential backoff. Quick-tunnel URLs change after a restart, so re-copy `connection.md`.
* **Heartbeat:** every 10 s OpenPath calls `<public-url>/api/ping` to measure real latency.
* **Binary detection:** looks in PATH, `~/.local/bin`, Homebrew, `Program Files`, WinGet `Links`/`Packages`, or the path you set in Settings (with a **Browse** picker).
* **Missing binary?** The Tunnel popup shows OS-specific install commands with copy buttons and a **Run installer** button (winget / brew / no-sudo download to `~/.local/bin`).

---

## 8. Git Time Machine

* **Auto snapshots** (`git_auto_snapshot`):
  * `session` (default): on every AI `handshake()`, at most once every 15 min
  * `batch`: also before AI writes, patches, deletes and non-whitelisted commands (debounced to 30 s)
  * `off`
* **Snapshot** = `git init` if needed (plus a sensible `.gitignore` for fresh repos) → `git add -A` → `git commit -m "OpenPath Pre-AI Snapshot · <time> · <label>"`. Hooks and GPG signing are skipped so nothing can hang.
* **1-Click Rollback** = `git reset --hard <snapshot>` + `git clean -fd`. Ignored files such as `node_modules` are kept.
* **Safety points:** before every rollback, your current state (including uncommitted work) is committed and saved as `refs/openpath/safety-<ts>`. The Time Machine lists these so you can undo a rollback.
* **Prune** keeps the newest 20 safety refs and runs `git gc --prune=now`.
* The AI can call `git_snapshot()` itself. Rollback is operator-only.

---

## 9. MASTER STOP & CRUSH

![Crush](docs/screenshots/crush.png)

Press the red button or **`Ctrl+Shift+K`** anywhere in the dashboard. In one call (`POST /api/system/crush`):

1. **Process Tree Terminated:** every background daemon and running command, including all children, gets SIGKILL via `psutil`.
2. **Public Tunnels Severed:** `cloudflared` and `ngrok` are killed.
3. **Token Rotated:** a fresh `secrets.token_hex(20)`; agent sessions are dropped, so every remote script now gets 401.
4. **Queue Purged:** pending and approved-but-not-started tasks become `PURGED`.
5. **Workspace Locked:** read-only, mode forced to `MANUAL_APPROVAL`, all Bearer calls return **423** until you rearm.

The popup shows each stage with its timing, memory freed, connections severed, dirty files, an incident ID, **Rollback to last snapshot**, **Export incident (.json)** and **Generate New Token & Rearm**. Rearming issues a new token, unlocks the workspace and keeps Strict Approval on until you change it.

---

## 10. Python SDK (`openpath_client.py`)

Zero dependencies: it only imports `urllib`, `json`, `time` (plus `os`, `socket`, `base64` from the standard library). The copy inside `connection.md` already has your URLs and token. Standalone use reads `OPENPATH_URL`, `OPENPATH_FALLBACK_URL` and `OPENPATH_TOKEN`.

```python
from openpath_client import OpenPathClient, OpenPathError

op = OpenPathClient(agent="Claude")              # or OpenPathClient(base_url=..., token=..., fallback_url=...)
op.handshake()                                   # OS, shell, workspace summary, mode, permissions, URLs
op.goal()                                        # the project's goal.md (agents cannot rewrite it)
op.say("I wrote note.txt", to="Agent 2")         # shared message board
op.inbox()                                       # messages from the other agents
op.run_command("npm test", cwd=".", timeout=300) # -> {"stdout","stderr","exit_code","duration_ms",...}
op.run("git status")                             # same, but prints output
srv = op.run_command("npm run dev", background=True)   # -> {"pid": ...}
op.process_output(srv["pid"]); op.processes(); op.kill_pid(srv["pid"])
op.write_file("src/a.py", "print(1)\n")          # bytes are sent as base64 automatically
op.read_file("src/a.py")                         # -> str   (read_file_info / read_bytes for details)
op.patch_file("src/a.py", "print(1)", "print(2)")
op.patch_blocks("src/a.py", [{"search": "a", "replace": "b"}])
op.batch_write({"a.txt": "A", "docs/b.md": "# B"})
op.delete_path("tmp"); op.mkdir("src/lib"); op.stat("a.txt")
op.list_dir("."); print(op.tree(depth=3))
op.git_status(); op.git_snapshot("before refactor")
op.task("tsk_..."); op.wait_for_task("tsk_...")
```

| Behaviour | Detail |
| --- | --- |
| Approvals | `PENDING` responses are polled every `poll_interval` s (2 s) until done, up to `approval_timeout` (30 min). Rejected, expired or purged tasks raise `OpenPathError`. Pass `wait=False` to get the task dict back instead. |
| Long commands | `run_command` sends `wait:false`; the host runs the command in a thread and the SDK polls. No tunnel timeouts. |
| Failover | Tries the active URL first, then the others, on gateway errors or connection failures. |
| Errors | `OpenPathError(message, status, payload)`; `.code` is `jail`, `blacklist`, `protected`, `permission`, `locked`, `crushed`, … |
| CLI | `python openpath_client.py handshake / run "<cmd>" / read <path> / tree [path] / ps` |

See [`examples/example_agent.py`](examples/example_agent.py) for a full session.

---

## 11. HTTP API reference

Auth: **B** = `Authorization: Bearer <token>` (remote AI) · **UI** = local dashboard only (localhost + no proxy headers + `X-OpenPath-UI-Key`) · **B/UI** = either.

| Method | Path | Auth | Purpose |
| --- | --- | :---: | --- |
| GET | `/` | – | Dashboard (local) / "gateway online" page (remote) |
| GET | `/api/ping` | – | Health check `{"ok":true,"service":"openpath"}` |
| GET | `/api/handshake` | B | OS, shell, workspace tree summary, tools, mode, permissions, whitelist, tunnel URLs, and the agent lane (goal, teammates) |
| GET | `/api/team/goal` | B | The project's `goal.md` text |
| POST | `/api/team/say` | B | `{"to":"all","body":"..."}` posts on the shared board |
| GET | `/api/team/inbox?since=` | B | Messages on the shared board since a timestamp |
| POST | `/api/home/start` | UI | Create the project, set Full Autonomous, optionally start Cloudflare, return one connection block |
| GET | `/api/projects` | UI | Every project, its agents, the step feed and the message board |
| POST | `/api/projects/{id}/start` · `/stop` | UI | Run or stop the local OpenAI-compatible agents for that project |
| POST | `/api/exec` | B | `{"cmd","cwd",".","background",false,"timeout",120,"shell":null,"wait":true}` → `DONE` result, `PENDING` (202) or `RUNNING` task (202) |
| POST | `/api/crud` | B | `{"op":"read|write|patch|delete|list|tree|batch|mkdir|stat", ...}` (see below) |
| GET | `/api/tasks/{task_id}` | B/UI | Poll a queued / async task |
| GET | `/api/exec/processes` | B/UI | Managed processes with CPU, RAM, ports |
| GET | `/api/exec/output/{pid}?lines=200` | B/UI | Tail of a process' output |
| POST | `/api/exec/kill/{pid}` | B/UI | Kill an OpenPath-managed process tree |
| GET | `/api/git/status` | B/UI | Repo, branch, dirty files, commits, snapshots, safety refs |
| POST | `/api/git/snapshot` | B/UI | `{"message": "..."}` |
| GET | `/api/state?cursor=N` | UI | Everything the dashboard needs, with incremental logs since `cursor` |
| POST | `/api/config/update` | UI | Partial update of any setting (section 12), saved to `openpath_config.json` |
| POST | `/api/config/reset` | UI | Safe defaults (keeps workspace, token, tunnel credentials) |
| POST | `/api/tunnel/control` | UI | `{"action":"start|stop|restart|ping|install","provider":"cloudflare|ngrok"}` · `{"action":"save_authtoken","value":"..."}` · `{"action":"set_custom_url","value":"https://..."}` · `{"action":"set_simultaneous","value":true}` |
| GET | `/api/tasks` | UI | Pending + recent tasks |
| POST | `/api/tasks/{id}/approve` | UI | `{"command": "edited cmd", "content": "edited file", "whitelist": false}` |
| POST | `/api/tasks/{id}/reject` | UI | `{"reason": "..."}` |
| GET | `/api/git/show?commit=<hash>` | UI | Files changed in a commit |
| POST | `/api/git/rollback` | UI | `{"commit": null|"<hash>", "clean": true}` |
| POST | `/api/git/prune` | UI | Prune safety refs + `git gc` |
| POST | `/api/system/rotate-token` | UI | New Bearer token |
| POST | `/api/system/crush` | UI | 5-stage lockdown → report |
| POST | `/api/system/rearm` | UI | New token, unlock, leave lockdown |
| GET | `/api/connection-md?download=1` | UI | Live `connection.md` |
| GET | `/api/sdk?download=1&raw=0` | UI | `openpath_client.py` with injected URLs and token |
| POST | `/api/selftest` | UI | Ping localhost + every public URL |
| GET | `/api/audit?q=&category=&limit=&offset=` | UI | Events + counters (`category`: terminal, crud, approvals, blocked, errors, system) |
| GET | `/api/audit/{id}` · POST `/api/audit/{id}/recheck` | UI | Event detail / re-evaluate against current rules |
| GET | `/api/audit/export?format=csv|json` | UI | Export |
| POST | `/api/audit/clear` | UI | Clear the audit log |
| GET | `/api/fs/validate?path=` · `/api/fs/browse?path=&files=0` | UI | Workspace validation / folder browser |
| GET | `/api/ui/tree` · `/api/ui/file?path=` · POST `/api/ui/exec` | UI | Dashboard tree, file preview, operator terminal |

**CRUD bodies**

```jsonc
{"op":"read",  "path":"src/a.py", "max_bytes":100000, "encoding":"utf-8|base64"}
{"op":"write", "path":"src/a.py", "content":"...", "encoding":"utf-8|base64"}
{"op":"patch", "path":"src/a.py", "search":"old", "replace":"new", "replace_all":false}
{"op":"patch", "path":"src/a.py", "blocks":[{"search":"a","replace":"b"},{"search":"c","replace":"d"}]}
{"op":"batch", "files":{"a.txt":"A","b/c.txt":"C"}}         // or [{"path":..,"content":..,"encoding":..}]
{"op":"delete","path":"tmp"}
{"op":"list",  "path":".", "show_all":false}
{"op":"tree",  "path":".", "depth":4, "show_all":false, "max_entries":3000}
{"op":"mkdir", "path":"src/lib"}
{"op":"stat",  "path":"a.txt"}
```

**Responses**

```json
{"ok": true,  "status": "DONE",    "result": {"stdout": "...", "stderr": "", "exit_code": 0, "duration_ms": 41.2}}
{"ok": true,  "status": "PENDING", "task_id": "tsk_1a2b3c4d5e6f", "message": "Queued for operator approval…"}
{"ok": false, "status": "BLOCKED", "error": "Blocked by Path Jail: …", "code": "jail"}
```

| HTTP | Meaning |
| --- | --- |
| 200 / 202 | Done / queued or running |
| 400 / 404 / 409 / 422 | Bad request · not found · conflict · patch search text not found or ambiguous |
| 401 | Missing or wrong token |
| 403 | Blocked: permission, jail, protected file, Safety Shield, local-only endpoint |
| 423 | Workspace locked or lockdown |
| 429 | Rate-limited auth or too many processes |

```bash
curl -s -X POST "$OPENPATH_URL/api/crud" \
  -H "Authorization: Bearer $OPENPATH_TOKEN" -H "Content-Type: application/json" \
  -H "ngrok-skip-browser-warning: true" \
  -d '{"op":"tree","path":".","depth":2}'
```

---

## 12. Configuration reference

`openpath_config.json` (edited from the Settings tab; every key can be sent to `POST /api/config/update`):

| Key | Default | Description |
| --- | --- | --- |
| `workspace` | `~/OpenPath_Workspace` | Jail root (absolute path; drive roots and system folders are rejected) |
| `workspace_locked` | `false` | Read-only freeze |
| `mode` | `SMART_HYBRID` | `FULL_AUTO` · `SMART_HYBRID` · `MANUAL_APPROVAL` |
| `preset` | `custom` | `full` · `readonly` · `custom` (full/readonly overwrite `permissions`) |
| `permissions` | all `true` | `allow_read`, `allow_write`, `allow_patch`, `allow_delete`, `allow_exec` |
| `shell` | `auto` | `auto` · `powershell` · `cmd` · `bash` · `sh` · `wsl` |
| `timeout` | `120` | Seconds for foreground commands (5–7200) |
| `max_read_bytes` | `2097152` | Read cap per file |
| `max_output_bytes` | `1048576` | stdout/stderr cap returned per command |
| `inject_ci_env` | `true` | Inject `CI=true`, `NO_COLOR=1`, … |
| `strict_path_guard` | `true` | Command path guard |
| `approval_timeout` | `3600` | Seconds before a queued task expires |
| `whitelist` | `ls, dir, pwd, git status, git diff, git log, git branch, node -v, npm -v, python --version, echo, …` | Smart Hybrid auto-run commands |
| `custom_blacklist` | `[]` | Extra blocked substrings |
| `protected_patterns` | `.env.production, id_rsa, *.pem, .git/config, secrets.yaml` | Files hidden from the AI |
| `excluded_dirs` | `.git, node_modules, .venv, venv, __pycache__, dist, build, .next, .cache` | Hidden from list/tree |
| `git_auto_snapshot` | `session` | `off` · `session` · `batch` |
| `git_max_snapshots` | `50` | Commits listed in the Time Machine |
| `heartbeat` | `true` | 10 s latency probes |
| `tunnel.cloudflared_path` / `tunnel.ngrok_path` | `""` | Empty = auto-detect |
| `tunnel.cf_mode` | `quick` | `quick` · `named` |
| `tunnel.cf_tunnel_token` / `tunnel.cf_named_url` | `""` | Named tunnel settings |
| `tunnel.ngrok_authtoken` | `""` | Passed as `NGROK_AUTHTOKEN` |
| `tunnel.ngrok_region` | `auto` | `auto, us, eu, ap, au, sa, jp, in` |
| `tunnel.custom_url` | `""` | Extra advertised URL |
| `tunnel.run_simultaneous` | `true` | Keep both tunnels up |
| `tunnel.auto_reconnect` | `true` | Restart crashed tunnels |
| `tunnel.autostart` | `none` | `none · cloudflare · ngrok · both` on boot |
| `token`, `token_created` | generated | Bearer token (never returned in `config`; shown only to the local dashboard) |

---

## 13. Command-line flags & environment variables

```text
python server.py [--host 127.0.0.1] [--port 8000] [--workspace PATH]
                 [--mode FULL_AUTO|SMART_HYBRID|MANUAL_APPROVAL]
                 [--tunnel none|cloudflare|ngrok|both] [--rotate-token] [--open]
```

| Env var | Meaning |
| --- | --- |
| `OPENPATH_HOST`, `OPENPATH_PORT`, `OPENPATH_WORKSPACE` | Same as the flags |
| `OPENPATH_DATA_DIR` | Where `openpath_config.json` and `openpath_audit.db` live (default: next to `server.py`) |
| `OPENPATH_URL`, `OPENPATH_FALLBACK_URL`, `OPENPATH_TOKEN`, `OPENPATH_LOCAL_URL` | Used by the SDK when not injected |

Keep `--host 127.0.0.1`. Tunnels connect locally, so binding to `0.0.0.0` only exposes the Bearer API to your LAN.

---

## 14. Project structure

```
OpenPath/
├── server.py               # FastAPI backend — the whole engine (jail, CRUD, exec, tunnels, git, crush, audit, API)
├── openpath_cli.py         # Command line. From this folder the command is op
├── op.bat                  # Windows: op up, op start, op down
├── op                      # macOS and Linux: ./op up
├── index.html              # Unified single-page dashboard (designs 1–5) — vanilla JS, no build step
├── openpath_client.py      # Zero-dependency Python SDK (values injected when served by OpenPath)
├── requirements.txt        # fastapi, uvicorn, psutil, pydantic
├── start_openpath.bat      # Windows 1-click launcher (venv + deps + binary checks)
├── start_openpath.sh       # macOS / Linux 1-click launcher
├── install.sh              # Linux one-line installer (packages, clone, venv, op, desktop entry)
├── examples/
│   └── example_agent.py    # A full AI-style session with the SDK
├── packaging/
│   └── build.py            # Builds the dashboard and the op command from this source
├── tests/
│   ├── test_smoke.py       # end-to-end checks against a throw-away server
│   ├── test_agents.py      # two agent jails, shared goal, message board, fake local model
│   ├── test_cli.py         # command line against a throw-away server
│   └── test_tunnels_fake.py# Tunnel manager with fake cloudflared/ngrok binaries (10 checks)
├── website/                # Marketing site source (openpath.biz.id is still deployed from the separate opwebui project)
├── design/1.html … 5.html  # The original UI design files that were unified
├── docs/
│   ├── AI-AGENTS.md        # Agent guide: connect, SDK, API, rules, workflows
│   ├── SPEC.md             # The original build specification
│   └── screenshots/        # Real screenshots of the running app
├── CHANGELOG.md
├── LICENSE
└── .gitignore              # ignores .venv, openpath_config.json, openpath_audit.db
# created at runtime:  openpath_config.json · openpath_audit.db
```

---

## 15. Testing

```bash
pip install -r requirements.txt
python tests/test_smoke.py          # path jail, CRUD, modes, approvals + edits, whitelist, blacklist,
                                    # daemons, timeouts, git snapshot/rollback, connection.md, SDK failover,
                                    # audit, token rotation, crush (<100 ms) & rearm
python tests/test_agents.py         # per-agent jails, shared goal.md, message board, fake local runner
python tests/test_tunnels_fake.py   # URL capture, primary/fallback, injection, auto-reconnect, crush severing
```

Both tests start their own server on a free port with temporary data and workspace folders, so your real config is never touched.

---

## 16. Troubleshooting & FAQ

**The dashboard says "server unreachable" or "new dashboard key".** The server was restarted. Reload the page; the UI key changes on every start.

**Port 8000 is busy.** Run `python server.py --port 8010`. Tunnels and `connection.md` follow the port automatically.

**Cloudflare tunnel stays on "starting".** Look at the *Live connection log* in the Tunnel popup. Corporate networks sometimes block Cloudflare's QUIC; cloudflared normally falls back to HTTP/2 by itself. Try Ngrok as the fallback.

**Ngrok error `ERR_NGROK_4018`.** You need a (free) authtoken. Paste it in the Tunnel popup and click Save.

**The AI says "403 / blocked".** That's the policy working. Open the event in **Activity**: the inspector says exactly which rule blocked it, and **Re-check vs current rules** tells you whether it would pass now.

**The AI says "401".** The token was rotated (manually, by Crush or by Rearm). Copy `connection.md` again.

**Commands hang until timeout.** Something is waiting for input. Add `--yes`, `-y` or `--no-input`, or run it with `background=True`.

**Windows: PowerShell scripts blocked?** OpenPath launches PowerShell with `-ExecutionPolicy Bypass -NonInteractive` and an encoded command, so quoting and execution-policy problems are avoided.

**Can two AIs connect at once?** Yes. Each shows up under its `X-OpenPath-Agent` name, and all share the same rules and queue.

**Offline use?** Everything works locally. Only the Google Fonts and Material Symbols icons need internet; without them the UI falls back to system fonts.

---

## 17. How the 5 designs were unified

| Design file | Became |
| --- | --- |
| `1.html`: workspace dashboard (jail permissions, tree, safety snapshot, approval card with 3-way diff, terminal + daemons, dual tunnels, connection.md card) | **Dashboard** tab cards, **Approval & Diff Inspector** popup, **terminal drawer** |
| `2.html`: connection.md Onboarding Studio & Tunnel Secret Manager | **Connection Studio** tab and the **Connect AI** wizard popup |
| `3.html`: "System crushed & sealed" lockdown screen | **Master Stop & Crush** popup + lockdown banner |
| `4.html`: Audit Telemetry (table + inspector drawer) | **Activity & Audit** tab |
| `5.html`: System Settings & Security Boundaries | **Settings** tab (6 collapsible sections + sticky save bar) |

The shared header from all designs (brand, connected-AI pill, workspace pill, mode switcher, crush button) became the global top bar. The design tokens (Obsidian `#141310`, Terracotta `#D97757/#FFB59E`, Sage `#86D8A2`, Ochre `#FEB956`, Crimson `#FFB4AB/#93000A`, Parchment `#E6E2DC`, Inter + JetBrains Mono + Newsreader) were turned into one hand-written CSS design system with Liquid Glass panels (`backdrop-filter: blur(28px) saturate(165%)`) and warm ambient glows. That removes the Tailwind CDN dependency. Every mock value in the designs is replaced by live data from `server.py`.

---

## 18. License

MIT. See [LICENSE](LICENSE). Use at your own risk: you are giving an AI access to part of your computer, so read [Security model](#6-security-model) first.

---

## 19. Build your own application

Clone this repository, change `server.py` or `index.html`, then build on the computer the app is for. Windows cannot produce a Mac app, and a Mac cannot produce a Windows exe.

```bat
py -3 packaging/build.py
```

```bash
python3 packaging/build.py
```

The first run installs the Python libraries and PyInstaller into the Python you used to start it. Build with that same Python. An exe made by a Python that cannot import fastapi opens and closes, because those libraries were never put inside it.

The result is `packaging/dist/OpeNpaTh.exe` on Windows, `packaging/dist/OpeNpaTh.app` on macOS, or `packaging/dist/OpeNpaTh` on Linux, plus `packaging/dist/op.exe` on Windows or `packaging/dist/op` on macOS and Linux.

On Windows, double-click `OpeNpaTh.exe`. The first click installs it for your account (no administrator password): it copies itself to `%LOCALAPPDATA%\OpeNpaTh`, adds a desktop shortcut, a Start Menu folder, and an entry in Settings → Apps. Then it opens the dashboard. The next click of the shortcut just opens it. If it is already running, the click opens that dashboard. Uninstall from the Start Menu item **Uninstall OpeNpaTh**, or from Settings → Apps. On macOS double-click the app. On Linux double-click `OpeNpaTh.desktop`. Config and the audit log stay in the install folder, so building again does not wipe them.

`start_openpath.bat` and `start_openpath.sh` remain the way to run the dashboard from source without packaging.

---

## 20. Command line

The command is `op`. It uses the same server as the dashboard. With no arguments it prints the short guide.

From this folder on Windows:

```bat
op up
op start --folder D:\work\demo --goal "write a note" --agents 2 --separate --no-tunnel
op activity
op activity --agent "Agent 1"
op down
```

On macOS and Linux:

```bash
./op up
./op start --folder ~/work/demo --goal "write a note" --agents 2 --separate --no-tunnel
./op down
```

`op up` prints the endpoint and the API key to copy into an AI agent. The same values are in `connection.md` in the dashboard.

`py -3 openpath_cli.py` and `python3 openpath_cli.py` are the same program if `op` is not on your PATH yet.

`start` matches Home: folder, goal, agent count, one folder each, and a folder per agent (`--agent-folder`, repeat it). `--no-tunnel` keeps it on this computer. `access full --yes` opens the folder fence for this process. Disk-wipe commands stay blocked. `browse` opens File Explorer, Finder, or the Linux folder window. `validate` checks a folder before you use it.

After `packaging/build.py`, run `packaging/dist/op.exe` (or `packaging/dist/op` on macOS and Linux). Change `openpath_cli.py` or `server.py`, build again, and that `op` is the one you run.
