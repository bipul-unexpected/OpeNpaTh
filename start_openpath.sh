#!/usr/bin/env bash
# =============================================================================
#  OpenPath — 1-click launcher for Linux / macOS
#  Usage:  ./start_openpath.sh [--port 8000] [--workspace ~/Projects/app] [--tunnel cloudflare]
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

GREEN='\033[0;32m'; YELLOW='\033[0;33m'; RED='\033[0;31m'; DIM='\033[2m'; NC='\033[0m'
say()  { printf "${GREEN}[OpenPath]${NC} %s\n" "$*"; }
warn() { printf "${YELLOW}[OpenPath]${NC} %s\n" "$*"; }
die()  { printf "${RED}[OpenPath]${NC} %s\n" "$*"; exit 1; }

# 1. Python ≥ 3.9 -------------------------------------------------------------
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || die "Python 3.9+ is required. Install it from https://www.python.org/downloads/ (or: brew install python / sudo apt install python3 python3-venv)."
say "Using $($PY --version 2>&1)"

# 2. Virtual environment + dependencies ---------------------------------------
if [ ! -x ".venv/bin/python" ]; then
  say "Creating virtual environment in .venv ..."
  if ! "$PY" -m venv .venv 2>/dev/null; then
    warn "python venv module unavailable (Debian/Ubuntu: sudo apt install python3-venv). Falling back to a user install."
    "$PY" -m pip install --user -q -r requirements.txt || "$PY" -m pip install --user --break-system-packages -q -r requirements.txt
    VPY="$PY"
  fi
fi
VPY="${VPY:-.venv/bin/python}"
if ! "$VPY" -c "import fastapi, uvicorn, psutil, pydantic" 2>/dev/null; then
  say "Installing Python dependencies (fastapi, uvicorn, psutil, pydantic) ..."
  "$VPY" -m pip install -q --upgrade pip >/dev/null 2>&1 || true
  "$VPY" -m pip install -q -r requirements.txt
fi
say "Python dependencies OK"

# 3. Tunnel binaries & git (optional) -----------------------------------------
check_bin() {
  local name="$1" hint="$2"
  if command -v "$name" >/dev/null 2>&1 || [ -x "$HOME/.local/bin/$name" ] || [ -x "/opt/homebrew/bin/$name" ]; then
    say "$name found ✓"
  else
    warn "$name not found — $hint"
  fi
}
if [[ "$(uname -s)" == "Darwin" ]]; then
  check_bin cloudflared "install: brew install cloudflared   (or use the 'Run installer' button in the Tunnel popup)"
  check_bin ngrok       "install: brew install ngrok         (optional fallback tunnel)"
else
  check_bin cloudflared "use the 'Run installer' button in the Tunnel popup, or see https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  check_bin ngrok       "optional fallback tunnel — https://ngrok.com/download"
fi
check_bin git "needed for the Git Time Machine — https://git-scm.com/downloads"

# 4. Launch --------------------------------------------------------------------
say "Starting OpenPath …  (Ctrl+C to stop; all managed processes & tunnels are terminated)"
exec "$VPY" server.py --open "$@"
