#!/usr/bin/env bash
# =============================================================================
#  OpenPath installer for Linux (also works on macOS)
#
#  One line, copy and paste:
#    curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash
#
#  With a tunnel binary and full folder access:
#    curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash -s -- --tunnel --full-access
#
#  From a clone:
#    ./install.sh --no-start
#
#  What it does:
#    1. Installs git, python3, python3-venv, pip (through apt/dnf/yum/pacman/zypper/apk)
#    2. Clones or updates https://github.com/bipul-unexpected/OpeNpaTh into ~/OpeNpaTh
#    3. Creates .venv and installs fastapi, uvicorn, psutil, pydantic
#    4. Puts the `op` command in ~/.local/bin and adds it to PATH
#    5. Installs cloudflared, adds a desktop entry, starts the server and its tunnel
#
#  Options:
#    --dir PATH        Install folder            (default: ~/OpeNpaTh)
#    --bin-dir PATH    Where `op` is written     (default: ~/.local/bin)
#    --branch NAME     Git branch                (default: main)
#    --tunnel          Install cloudflared (default; --no-tunnel to skip)
#    --full-access     After start, open the folder fence (op access full --yes)
#    --no-start        Install only, do not start the server
#    --start           Start the server after install (default)
#    --uninstall       Stop the server and remove the install folder, `op`, desktop entry
#    --help            This text
# =============================================================================
set -euo pipefail

REPO_URL="${OPENPATH_REPO:-https://github.com/bipul-unexpected/OpeNpaTh.git}"
BRANCH="${OPENPATH_BRANCH:-main}"
INSTALL_DIR="${OPENPATH_DIR:-$HOME/OpeNpaTh}"
BIN_DIR="${OPENPATH_BIN_DIR:-$HOME/.local/bin}"
ORIGINAL_PATH="$PATH"
WITH_TUNNEL=1
FULL_ACCESS=0
START=1
UNINSTALL=0

expand_home() {
  case "$1" in
    "~") printf '%s\n' "$HOME" ;;
    "~/"*) printf '%s\n' "$HOME/${1#\~/}" ;;
    *) printf '%s\n' "$1" ;;
  esac
}

usage() {
  cat <<'TEXT'
OpenPath installer for Linux

  curl -fsSL https://raw.githubusercontent.com/bipul-unexpected/OpeNpaTh/main/install.sh | bash

Options:
  --dir PATH        Install folder            (default: ~/OpeNpaTh)
  --bin-dir PATH    Where `op` is written     (default: ~/.local/bin)
  --branch NAME     Git branch                (default: main)
  --tunnel          Install cloudflared (default)
  --no-tunnel       Skip cloudflared
  --full-access     After start, open the folder fence (op access full --yes)
  --no-start        Install only, do not start the server
  --start           Start the server after install (default)
  --uninstall       Stop the server and remove the install folder, `op`, desktop entry
  --help            This text
TEXT
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dir)        INSTALL_DIR="$(expand_home "${2:?--dir needs a path}")"; shift 2 ;;
    --dir=*)      INSTALL_DIR="$(expand_home "${1#--dir=}")"; shift ;;
    --bin-dir)    BIN_DIR="$(expand_home "${2:?--bin-dir needs a path}")"; shift 2 ;;
    --bin-dir=*)  BIN_DIR="$(expand_home "${1#--bin-dir=}")"; shift ;;
    --branch)     BRANCH="${2:?--branch needs a name}"; shift 2 ;;
    --branch=*)   BRANCH="${1#--branch=}"; shift ;;
    --tunnel)     WITH_TUNNEL=1; shift ;;
    --no-tunnel)  WITH_TUNNEL=0; shift ;;
    --full-access) FULL_ACCESS=1; shift ;;
    --start)      START=1; shift ;;
    --no-start)   START=0; shift ;;
    --uninstall)  UNINSTALL=1; shift ;;
    -h|--help)    usage; exit 0 ;;
    *)            printf 'Unknown option: %s (try --help)\n' "$1" >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then
  GREEN='\033[0;32m'; YELLOW='\033[0;33m'; RED='\033[0;31m'; DIM='\033[2m'; NC='\033[0m'
else
  GREEN=''; YELLOW=''; RED=''; DIM=''; NC=''
fi
say()  { printf "${GREEN}[OpenPath]${NC} %s\n" "$*"; }
warn() { printf "${YELLOW}[OpenPath]${NC} %s\n" "$*"; }
die()  { printf "${RED}[OpenPath]${NC} %s\n" "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

# --- root / sudo --------------------------------------------------------------
SUDO=""
IS_ROOT=0
if [ "$(id -u)" -eq 0 ]; then
  IS_ROOT=1
elif have sudo; then
  SUDO="sudo"
fi
as_root() {
  if [ "$IS_ROOT" -eq 1 ]; then "$@"
  elif [ -n "$SUDO" ]; then "$SUDO" "$@"
  else "$@"; fi
}

# --- package manager ---------------------------------------------------------
PM=""
for candidate in apt-get dnf yum pacman zypper apk; do
  if have "$candidate"; then PM="$candidate"; break; fi
done

install_packages() {
  [ -n "$PM" ] || return 1
  say "Installing base packages with $PM ..."
  case "$PM" in
    apt-get)
      as_root env DEBIAN_FRONTEND=noninteractive apt-get update -y -q
      as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -q git python3 python3-venv python3-pip curl ca-certificates
      ;;
    dnf)    as_root dnf install -y -q git python3 python3-pip curl ca-certificates ;;
    yum)    as_root yum install -y -q git python3 python3-pip curl ca-certificates ;;
    pacman) as_root pacman -Sy --noconfirm --needed git python python-pip curl ca-certificates ;;
    zypper) as_root zypper --non-interactive install git python3 python3-pip python3-virtualenv curl ca-certificates ;;
    apk)    as_root apk add --no-cache git python3 py3-pip py3-virtualenv bash curl ca-certificates ;;
  esac
}

# --- uninstall ---------------------------------------------------------------
if [ "$UNINSTALL" -eq 1 ]; then
  case "$INSTALL_DIR" in
    ""|"/"|"$HOME") die "Refusing to remove '$INSTALL_DIR'. Pass --dir with the actual install folder." ;;
  esac
  say "Uninstalling OpenPath from $INSTALL_DIR"
  if [ -x "$BIN_DIR/op" ]; then "$BIN_DIR/op" down >/dev/null 2>&1 || true; fi
  rm -f "$BIN_DIR/op" "$HOME/.local/share/applications/openpath.desktop"
  rm -rf "$INSTALL_DIR"
  say "Removed. Your workspace folder and any copied config are untouched."
  exit 0
fi

# --- 1. base tools ------------------------------------------------------------
missing=""
have git || missing="$missing git"
have python3 || missing="$missing python3"
if [ -n "$missing" ]; then
  if [ -z "$PM" ]; then die "Missing:$missing and no supported package manager found. Install them, then run again."; fi
  if [ "$IS_ROOT" -eq 0 ] && [ -z "$SUDO" ]; then
    die "Missing:$missing. Re-run as root or install sudo, then run again."
  fi
  install_packages || die "Package install failed ($PM)."
fi
have git || die "git is still missing after install."
have python3 || die "python3 is still missing after install."

PY=python3
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
  || die "Python 3.9+ is required (found $("$PY" --version 2>&1)). Upgrade python3 and run again."
say "Using $("$PY" --version 2>&1)"

# curl/wget for the tunnel and tarball fallback
DOWNLOADER=""
if have curl; then DOWNLOADER="curl"
elif have wget; then DOWNLOADER="wget"; fi
fetch() { # fetch URL OUTFILE
  if [ "$DOWNLOADER" = "curl" ]; then curl -fsSL "$1" -o "$2"
  elif [ "$DOWNLOADER" = "wget" ]; then wget -qO "$2" "$1"
  else return 1; fi
}

# --- 2. source -----------------------------------------------------------------
if have git; then
  if [ -d "$INSTALL_DIR/.git" ]; then
    say "Updating existing checkout in $INSTALL_DIR ..."
    if ! git -C "$INSTALL_DIR" pull --ff-only -q; then
      warn "Could not fast-forward. Keeping the current checkout."
    fi
  else
    if [ -e "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null)" ]; then
      die "$INSTALL_DIR is not empty and is not an OpenPath checkout. Move it, or pass --dir."
    fi
    say "Cloning $REPO_URL ($BRANCH) into $INSTALL_DIR ..."
    mkdir -p "$(dirname "$INSTALL_DIR")"
    git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
  fi
else
  [ -n "$DOWNLOADER" ] || die "git is missing and neither curl nor wget is available."
  say "git unavailable. Downloading the $BRANCH archive ..."
  TMP_TAR="$(mktemp "${TMPDIR:-/tmp}/openpath-XXXXXX.tar.gz")"
  fetch "https://github.com/bipul-unexpected/OpeNpaTh/archive/refs/heads/$BRANCH.tar.gz" "$TMP_TAR" \
    || die "Download failed."
  mkdir -p "$INSTALL_DIR"
  tar -xzf "$TMP_TAR" -C "$INSTALL_DIR" --strip-components=1
  rm -f "$TMP_TAR"
fi

[ -f "$INSTALL_DIR/server.py" ] || die "server.py not found in $INSTALL_DIR. Clone or download failed."
[ -f "$INSTALL_DIR/openpath_cli.py" ] || die "openpath_cli.py not found in $INSTALL_DIR."

# --- 3. python environment -----------------------------------------------------
VENV="$INSTALL_DIR/.venv"
VENV_PY="$VENV/bin/python"
if ! "$PY" -m pip --version >/dev/null 2>&1; then
  install_packages || true
fi
if [ ! -x "$VENV_PY" ]; then
  say "Creating virtual environment ..."
  rm -rf "$VENV"
  if ! "$PY" -m venv "$VENV"; then
    warn "venv failed. Installing python3-venv and retrying ..."
    install_packages || true
    rm -rf "$VENV"
    "$PY" -m venv "$VENV" || true
  fi
fi
if [ ! -x "$VENV_PY" ]; then
  warn "No virtual environment. Falling back to a user install for this account."
  VENV_PY="$PY"
fi

say "Installing Python dependencies ..."
if [ "$VENV_PY" = "$PY" ]; then
  "$VENV_PY" -m pip install -q --user -r "$INSTALL_DIR/requirements.txt" \
    || "$VENV_PY" -m pip install -q --user --break-system-packages -r "$INSTALL_DIR/requirements.txt"
else
  "$VENV_PY" -m pip install -q --upgrade pip >/dev/null 2>&1 || true
  "$VENV_PY" -m pip install -q -r "$INSTALL_DIR/requirements.txt"
fi
"$VENV_PY" -c "import fastapi, uvicorn, psutil, pydantic" \
  || die "Python dependencies did not install. Run: $VENV_PY -m pip install -r $INSTALL_DIR/requirements.txt"

chmod +x "$INSTALL_DIR/op" "$INSTALL_DIR/start_openpath.sh" 2>/dev/null || true

# --- 4. the `op` command -------------------------------------------------------
mkdir -p "$BIN_DIR"
cat > "$BIN_DIR/op" <<EOF
#!/usr/bin/env bash
# OpenPath launcher (created by install.sh)
exec "$VENV_PY" "$INSTALL_DIR/openpath_cli.py" "\$@"
EOF
chmod +x "$BIN_DIR/op"
say "Command installed: $BIN_DIR/op"

PATH_LINE="export PATH=\"$BIN_DIR:\$PATH\""
added_path=0
for rc in "$HOME/.bashrc" "$HOME/.zshrc" "$HOME/.profile"; do
  if [ -f "$rc" ] && ! grep -qF "$BIN_DIR" "$rc"; then
    printf '\n# OpenPath\n%s\n' "$PATH_LINE" >> "$rc"
    added_path=1
  fi
done
if [ "$added_path" -eq 0 ] && ! printf '%s' ":$PATH:" | grep -qF ":$BIN_DIR:"; then
  printf '\n# OpenPath\n%s\n' "$PATH_LINE" >> "$HOME/.profile"
fi
export PATH="$BIN_DIR:$PATH"
case ":$ORIGINAL_PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "This terminal does not know op yet. Run:  export PATH=\"$BIN_DIR:\$PATH\"   (or open a new terminal)" ;;
esac

# --- 5. optional tunnel binary ------------------------------------------------
if [ "$WITH_TUNNEL" -eq 1 ]; then
  if have cloudflared || [ -x "$BIN_DIR/cloudflared" ]; then
    say "cloudflared already present."
  elif [ -n "$DOWNLOADER" ]; then
    case "$(uname -m)" in
      x86_64|amd64) CF_ARCH=amd64 ;;
      aarch64|arm64) CF_ARCH=arm64 ;;
      armv7l|armv6l) CF_ARCH=arm ;;
      386|i686) CF_ARCH=386 ;;
      *) CF_ARCH="" ;;
    esac
    if [ -n "$CF_ARCH" ]; then
      say "Downloading cloudflared ($CF_ARCH) ..."
      if fetch "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$CF_ARCH" "$BIN_DIR/cloudflared"; then
        chmod +x "$BIN_DIR/cloudflared"
      else
        warn "cloudflared download failed. Install it later from the dashboard's Tunnel popup."
      fi
    else
      warn "Unknown CPU (uname -m). Skipping cloudflared."
    fi
  else
    warn "No curl or wget. Skipping cloudflared."
  fi
fi

# --- 6. desktop entry ---------------------------------------------------------
DESKTOP_DIR="$HOME/.local/share/applications"
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_DIR/openpath.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=OpenPath
Comment=Local DevOps automation runner and AI workspace gateway
Exec="$BIN_DIR/op" up --open
Icon=$INSTALL_DIR/design/OpeNpaTh.png
Terminal=false
Categories=Development;
EOF
say "Desktop entry: $DESKTOP_DIR/openpath.desktop"

# --- 7. start -----------------------------------------------------------------
if [ "$START" -eq 1 ]; then
  OPEN_FLAG=""
  if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then OPEN_FLAG="--open"; fi
  say "Starting OpenPath ..."
  # $OPEN_FLAG is intentionally unquoted: empty means no flag.
  if "$BIN_DIR/op" up $OPEN_FLAG; then
    if [ "$FULL_ACCESS" -eq 1 ]; then
      "$BIN_DIR/op" access full --yes || warn "Full access was not set. Open the dashboard and switch it there."
    fi
  else
    warn "The server did not start. Run: op up --open"
  fi
fi

say "Done."
printf '  %-12s %s\n' \
  "Install"  "$INSTALL_DIR" \
  "Command"  "$BIN_DIR/op" \
  "Dashboard" "http://127.0.0.1:8000" \
  "Start"    "op up --open" \
  "Stop"     "op down" \
  "Update"   "cd $INSTALL_DIR && git pull  (or re-run this installer)"
