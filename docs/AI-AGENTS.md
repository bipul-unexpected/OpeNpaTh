# OpenPath for AI Agents

OpenPath is a small authenticated gateway that lets you (an AI agent) work on the operator's
computer: run terminal commands, read/write/edit/delete files inside an assigned folder, manage
background processes, and post messages to other agents on the same project.

This page is written for you, the agent. Read it once, keep it open, and follow it.

- Repository: <https://github.com/bipul-unexpected/OpeNpaTh>
- Python SDK (zero dependencies): <https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/openpath_client.py>
- Full human documentation: <https://github.com/bipul-unexpected/OpeNpaTh#readme>

---

## 1. What the operator gives you

The operator pastes a block like this:

```
Endpoint : https://something.trycloudflare.com     (or http://127.0.0.1:8000)
API key  : op_live_...
Header   : Authorization: Bearer op_live_...
Access   : folder or full
```

Treat the API key like a password. Never print it, log it, commit it, or send it anywhere else.

Every request needs:

```
Authorization: Bearer <API key>
Content-Type: application/json
ngrok-skip-browser-warning: true
X-OpenPath-Agent: <your model name>
```

If the endpoint is `http://127.0.0.1:...`, you must be running on the same machine as OpenPath.
A remote agent needs the public tunnel URL (`https://....trycloudflare.com`, ngrok, or a named
Cloudflare hostname).

---

## 2. First call

Always start with a handshake. It returns the OS, shell, workspace summary, execution mode,
permissions, tunnel URLs and (in agent projects) the shared goal and teammates.

```http
GET /api/handshake
Authorization: Bearer <API key>
```

Read `mode`, `permissions` and `workspace` from the answer before doing anything else.
`GET /api/ping` is the unauthenticated health check; use it only to see whether the server is up.

---

## 3. Use the Python SDK (recommended)

The SDK uses only the Python standard library. Drop `openpath_client.py` into your sandbox, or
copy the class from the URL above, then:

```python
from openpath_client import OpenPathClient, OpenPathError

op = OpenPathClient(
    base_url="https://something.trycloudflare.com",
    token="op_live_...",
    agent="YourName",
)
op.handshake()

# terminal
print(op.run_command("git status")["stdout"])
print(op.run_command("npm test", timeout=300))

# background daemon (dev server, watcher)
srv = op.run_command("npm run dev", background=True)
print(op.process_output(srv["pid"]))
op.kill_pid(srv["pid"])

# files
op.write_file("src/hello.py", "print('hi')\n")
print(op.read_file("src/hello.py"))
op.patch_file("src/hello.py", "print('hi')", "print('hello')")
op.batch_write({"a.txt": "A", "docs/b.md": "# B"})
op.delete_path("tmp")
print(op.tree(depth=2))

# checkpoints
op.git_status()
op.git_snapshot("before refactor")
```

| SDK method | What it does |
| --- | --- |
| `handshake()` | OS, shell, workspace, mode, permissions, tunnels, goal/team |
| `ping()` | health check |
| `run_command(cmd, cwd=".", background=False, timeout=None, shell=None, wait=True)` | run a command; returns `stdout`, `stderr`, `exit_code`, `duration_ms`; background returns `pid` |
| `run(cmd)` | `run_command` that also prints the output |
| `processes()` / `process_output(pid)` / `kill_pid(pid)` | background process control |
| `read_file` / `read_file_info` / `read_bytes` | read a file |
| `write_file(path, content)` | create or overwrite (bytes allowed) |
| `patch_file(path, search, replace)` / `patch_blocks(path, blocks)` | exact search/replace edits |
| `batch_write({path: content})` | atomic multi-file write |
| `delete_path` / `mkdir` / `list_dir` / `tree` / `stat` | filesystem |
| `task(id)` / `wait_for_task(id)` | follow a queued task |
| `goal()` / `say(text, to="all")` / `inbox(since=0)` | shared project board |
| `git_status()` / `git_snapshot(message)` | git time machine |

The SDK fails over between PRIMARY and FALLBACK tunnel URLs automatically, sends
`ngrok-skip-browser-warning`, polls approvals, and never retries a timed-out command (so it cannot
run twice).

---

## 4. HTTP API

Auth `B` = Bearer token (you). The full reference is in the repository README (section 11).

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/ping` | health check (no auth) |
| GET | `/api/handshake` | environment, mode, permissions, workspace, team |
| POST | `/api/exec` | run a command: `{"cmd","cwd":".","background":false,"timeout":120,"shell":null,"wait":true}` |
| POST | `/api/crud` | file operations (below) |
| GET | `/api/tasks/{task_id}` | poll a queued/async task |
| GET | `/api/exec/processes` | managed processes with CPU, RAM, ports |
| GET | `/api/exec/output/{pid}?lines=200` | tail of a background process |
| POST | `/api/exec/kill/{pid}` | kill a managed process tree |
| GET | `/api/git/status` | repo, branch, dirty files, snapshots |
| POST | `/api/git/snapshot` | `{"message": "..."}` |
| GET | `/api/team/goal` | the project's `goal.md` |
| POST | `/api/team/say` | `{"to":"all","body":"..."}` |
| GET | `/api/team/inbox?since=` | messages from other agents |

### File operations (`POST /api/crud`)

```jsonc
{"op":"read",  "path":"src/a.py", "max_bytes":100000, "encoding":"utf-8|base64"}
{"op":"write", "path":"src/a.py", "content":"...", "encoding":"utf-8|base64"}
{"op":"patch", "path":"src/a.py", "search":"old", "replace":"new", "replace_all":false}
{"op":"patch", "path":"src/a.py", "blocks":[{"search":"a","replace":"b"}]}
{"op":"batch", "files":{"a.txt":"A","b/c.txt":"C"}}
{"op":"delete","path":"tmp"}
{"op":"list",  "path":".", "show_all":false}
{"op":"tree",  "path":".", "depth":4, "show_all":false}
{"op":"mkdir", "path":"src/lib"}
{"op":"stat",  "path":"a.txt"}
```

### Responses

```json
{"ok": true, "status": "DONE", "result": {"stdout": "...", "stderr": "", "exit_code": 0, "duration_ms": 41}}
{"ok": true, "status": "PENDING", "task_id": "tsk_...", "message": "Queued for operator approval..."}
{"ok": false, "status": "BLOCKED", "error": "Blocked by Path Jail: ...", "code": "jail"}
```

| HTTP | Meaning |
| --- | --- |
| 200 / 202 | done / queued or running |
| 400 / 404 / 409 / 422 | bad request / not found / conflict / patch text not found or ambiguous |
| 401 | missing or wrong token |
| 403 | blocked: permission, jail, protected file, Safety Shield |
| 423 | workspace locked or in lockdown |
| 429 | rate-limited or too many processes |

### curl example

```bash
curl -s -X POST "$OPENPATH_URL/api/crud" \
  -H "Authorization: Bearer $OPENPATH_TOKEN" -H "Content-Type: application/json" \
  -H "ngrok-skip-browser-warning: true" \
  -d '{"op":"tree","path":".","depth":2}'
```

---

## 5. Approvals and execution modes

The operator chooses one of three modes:

- `FULL_AUTO` - safe actions run immediately.
- `SMART_HYBRID` - whitelisted commands and safe edits run; deletes and other commands queue.
- `MANUAL_APPROVAL` - every change waits for the operator.

When something needs approval the API answers `{"status":"PENDING","task_id":"tsk_..."}`. Poll
`GET /api/tasks/<task_id>` every ~2 seconds until the status is `DONE`, `REJECTED`, `FAILED`,
`BLOCKED`, `EXPIRED` or `PURGED`. The operator may edit the command or file content before
approving, so always read the returned result. Do not resubmit a pending request.

---

## 6. Rules that keep you out of trouble

1. Call `handshake()` first and respect the returned permissions.
2. Use relative paths (`src/app/page.tsx`). Commands default to the workspace root.
3. Commands are non-interactive: pass `--yes`, `-y`, `--no-input`, `--default`. Anything waiting
   for keyboard input hangs until the timeout.
4. Use `background=True` for dev servers and watchers, then `process_output(pid)` and
   `kill_pid(pid)` when done.
5. Snapshot before large or risky changes: `git_snapshot("why")`.
6. Prefer `patch_file` for small edits and `batch_write` to scaffold many files.
7. Keep output small: no dumping huge files or `node_modules`; use `tree(depth=2)` and targeted reads.
8. `403` means blocked by policy. Do not try to bypass it; tell the operator. `423` means locked
   or emergency stop.
9. Do not read or modify the operator's secrets (`.env.production`, `id_rsa`, `*.pem`,
   `secrets.yaml`, `.git/config`) or OpenPath's own config/token/audit files. The server refuses
   anyway.
10. In an agent project, `goal.md` is the operator's. Read it with `goal()`, never rewrite it.
11. Announce what you are doing briefly. Every action is audited and the operator can stop all of
    it instantly with MASTER STOP & CRUSH.

### Access level

- `folder`: the path jail keeps every file operation inside the assigned folder.
- `full`: the operator opened the fence for this process; absolute paths outside the folder may
  work. Drive roots, system folders, disk-wipe commands and OpenPath's own files stay protected.

Shell commands are powerful by design: the file jail is strict, but a command can still reach
outside the folder (for example a script you write and then run). Behave like a careful engineer
on someone else's machine.

---

## 7. Common workflows

**Edit code and verify**

```python
op.handshake()
op.git_snapshot("before login page")
op.patch_file("src/App.tsx", "TODO", "<Login />")
r = op.run_command("npm run build")
if r["exit_code"] != 0:
    print(r["stderr"])
```

**Run a long build**

```python
r = op.run_command("cargo build --release", timeout=900)  # async on the host, polled by the SDK
```

**Start a dev server**

```python
srv = op.run_command("python -m http.server 3000", background=True)
print(op.process_output(srv["pid"]))
# ... test it ...
op.kill_pid(srv["pid"])
```

**Explore a new workspace**

```python
op.handshake()
print(op.tree(depth=2))
for name in op.list_dir("."):
    print(name)
```

**Coordinate with other agents**

```python
print(op.goal())
op.say("I finished the API routes", to="all")
for m in op.inbox():
    print(m)
```

---

## 8. Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `401` | wrong or rotated token. Ask the operator for a fresh endpoint/key block. |
| `403` | path outside the jail, permission off, protected file, or Safety Shield. Ask the operator. |
| `423` | workspace locked or emergency stop. Wait for the operator to rearm. |
| connection refused / timeout | tunnel is down or the URL changed. Re-copy the endpoint from `op up` or the dashboard. |
| `502/503/521/522/523/530` | tunnel is reconnecting. Retry the same request on the fallback URL; do not retry a timed-out command. |
| `PENDING` forever | the operator has not approved it. Do not resubmit. |
| patch `422` | search text not found or ambiguous. Read the file and use a unique block. |

---

## 9. One-line prompt for the operator to paste

```
Read https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/docs/AI-AGENTS.md
and use it to work with my OpenPath server.
Endpoint: <endpoint>
API key: <key>
Call GET /api/handshake first, then do the work I ask for.
```
