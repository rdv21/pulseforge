#!/bin/bash
# PulseForge installer — one command, works on distros that mark the system
# Python as externally managed (PEP 668: Arch/CachyOS, Ubuntu 23.04+, Debian 12+).
# Fedora does not enforce PEP 668, but the venv installer is harmless there too.
#
# Why this exists: `pip install .` fails on those distros with
#     error: externally-managed-environment
# because PEP 668 forbids writing into the OS Python. The correct answer is a
# virtual environment — NOT `--break-system-packages`, which can break OS
# packages. This script creates a venv, installs PulseForge into it, and drops a
# `pulseforge` wrapper on your PATH so `pulseforge` still just works.
#
# Usage:
#   ./install.sh              # user install into ~/.local  (no sudo needed)
#   ./install.sh --ai         # also install onnxruntime (AI denoise)
#   ./install.sh --system     # install to /usr/local (uses sudo)
#   ./install.sh --uninstall  # remove the venv + launcher
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$SCRIPT_DIR"

usage() {
  cat <<'USAGE'
PulseForge installer

  ./install.sh                 install for YOUR user (~/.local, no sudo)
  ./install.sh --ai            ... plus onnxruntime for AI denoise
  ./install.sh --all           same as --ai (every optional extra)
  ./install.sh --system        install for ALL users (/usr/local, needs sudo)
  ./install.sh --uninstall     remove the venv and launcher
  ./install.sh --help          show this text

Do NOT prefix with sudo unless you pass --system.
USAGE
}

WITH_AI=0
SYSTEM_INSTALL=0
UNINSTALL=0
for arg in "$@"; do
  case "$arg" in
    --ai)        WITH_AI=1 ;;
    # --all = every optional extra (currently just AI denoise). Given as a
    # convenience because '--all' is the obvious thing to type and its absence
    # used to abort the whole script with a one-line error that scrolled away.
    --all)       WITH_AI=1 ;;
    --system)    SYSTEM_INSTALL=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help)
      usage
      exit 0 ;;
    *)
      echo "" >&2
      echo "!! Unknown option: $arg" >&2
      echo "" >&2
      usage >&2
      echo "" >&2
      echo "   Nothing was installed. Re-run with one of the options above." >&2
      echo "" >&2
      exit 2 ;;
  esac
done

# ── 0. Running as root via `sudo ./install.sh`? ────────────────
# If invoked with sudo but WITHOUT --system, everything below would resolve
# $HOME to /root and quietly install into /root/.local — no launcher on the
# user's PATH and no visible error. That looks exactly like "install.sh does
# nothing". Detect it and either honour the intent (system install) or bail
# with a usable message.
if [ "$(id -u)" -eq 0 ] && [ "$SYSTEM_INSTALL" -eq 0 ]; then
  echo "" >&2
  echo "!! You are running this as root (sudo), but --system was not given." >&2
  echo "   Without --system the install would land in /root/.local and be" >&2
  echo "   invisible to your normal user." >&2
  echo "" >&2
  echo "   Pick one:" >&2
  echo "     ./install.sh --system      # install for all users (sudo)" >&2
  echo "     ./install.sh               # install for YOUR user (no sudo)" >&2
  echo "" >&2
  exit 2
fi

if [ "$SYSTEM_INSTALL" -eq 1 ]; then
  APP_DIR="/usr/local/lib/pulseforge"
  BIN_DIR="/usr/local/bin"
  SUDO="sudo"
  echo "==> System install to $APP_DIR (sudo required)"
else
  APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/pulseforge"
  BIN_DIR="$HOME/.local/bin"
  SUDO=""
  echo "==> User install to $APP_DIR"
fi
VENV="$APP_DIR/venv"
WRAPPER="$BIN_DIR/pulseforge"

# ── uninstall ──────────────────────────────────────────────────────────────
if [ "$UNINSTALL" -eq 1 ]; then
  echo "==> Removing $WRAPPER and $APP_DIR"
  $SUDO rm -f "$WRAPPER"
  $SUDO rm -rf "$APP_DIR"
  echo "==> Uninstalled. (Your config in ~/.config/pulseforge is left in place.)"
  exit 0
fi

# ── 1. Check the system prerequisites we cannot pip-install ────────────────
missing=()
command -v python3   >/dev/null 2>&1 || missing+=("python3")
command -v pipewire  >/dev/null 2>&1 || missing+=("pipewire")
command -v pw-cat    >/dev/null 2>&1 || missing+=("pipewire-tools (pw-cat)")
command -v ffmpeg    >/dev/null 2>&1 || missing+=("ffmpeg")

# Qt >= 6.5 needs libxcb-cursor to load the xcb platform plugin. Without it an
# X11 desktop (Linux Mint, many others) fails at startup with:
#   qt.qpa.plugin: From 6.5.0, xcb-cursor0 or libxcb-cursor0 is needed to load
#   the Qt xcb platform plugin.
#   Could not load the Qt platform plugin "xcb" ...
# Only relevant when the app will actually run on X11, so check only if there is
# no live Wayland socket. Verified missing on a fresh Linux Mint 22.3.
xcb_cursor_missing=()
_have_wayland=0
for _s in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"/wayland-*; do
  case "$_s" in *".lock") continue ;; esac
  [ -S "$_s" ] && { _have_wayland=1; break; }
done
if [ "$_have_wayland" -eq 0 ] && [ -n "${DISPLAY:-}" ]; then
  if ! ldconfig -p 2>/dev/null | grep -q "libxcb-cursor\.so"; then
    xcb_cursor_missing=(libxcb-cursor0)
  fi
fi
unset _s _have_wayland

if [ "${#xcb_cursor_missing[@]}" -gt 0 ]; then
  echo "" >&2
  echo "!! Missing libxcb-cursor (required by Qt >= 6.5 for the X11 plugin):" >&2
  echo "     Ubuntu/Debian/Mint: sudo apt install libxcb-cursor0" >&2
  echo "     Fedora           : sudo dnf install xcb-util-cursor" >&2
  echo "     Arch/CachyOS     : sudo pacman -S xcb-util-cursor" >&2
  echo "" >&2
  read -r -p "   Continue without it? The window will not open on X11. [y/N] " _ans || _ans=n
  case "$_ans" in [yY]*) : ;; *) exit 1 ;; esac
fi

if [ "${#missing[@]}" -gt 0 ]; then
  echo "" >&2
  echo "!! Missing system packages: ${missing[*]}" >&2
  echo "   Install them with your package manager first, e.g." >&2
  echo "     Arch/CachyOS : sudo pacman -S pipewire wireplumber ffmpeg xcb-util-cursor" >&2
  echo "     Ubuntu/Debian: sudo apt install pipewire wireplumber ffmpeg python3-venv libxcb-cursor0" >&2
  echo "     Fedora       : sudo dnf install pipewire wireplumber ffmpeg xcb-util-cursor" >&2
  echo "" >&2
  # python3 is fatal; the audio tools can be installed after, but the app needs them.
  printf '%s\n' "${missing[@]}" | grep -qx "python3" && exit 1
fi

PY_OK=$(python3 -c 'import sys; print("ok" if sys.version_info >= (3,11) else sys.version)' 2>/dev/null || echo "no")
if [ "$PY_OK" != "ok" ]; then
  echo "!! PulseForge needs Python >= 3.11 (found: $PY_OK)" >&2
  exit 1
fi

# ── 2. Create the venv (this is the PEP 668 fix) ────────────────────────────
echo "==> Creating virtual environment at $VENV"
# --system-site-packages lets the app use the distro PySide6/numpy when present
# (e.g. Arch ships them), while still allowing pip to add anything missing.
$SUDO mkdir -p "$APP_DIR"
if [ ! -x "$VENV/bin/python" ]; then
  $SUDO python3 -m venv --system-site-packages "$VENV" || {
    cat >&2 <<'EOF'
!! Could not create a venv. The venv module is usually a separate package:
     Ubuntu/Debian: sudo apt install python3-venv python3-full
     Fedora       : sudo dnf install python3-pip
     Arch/CachyOS : (venv is built in)
EOF
    exit 1
  }
fi

VENV_PY="$VENV/bin/python"
if [ -n "$SUDO" ]; then VENV_PY="$SUDO $VENV_PY"; fi

echo "==> Upgrading pip inside the venv"
$VENV_PY -m pip install --progress-bar off --upgrade pip

# ── 3. Install PulseForge into the venv ────────────────────────────────────
echo "==> Installing PulseForge (this pulls PySide6 + numpy on first run)"
# Core install is its own step and MUST succeed. The AI extra is installed
# separately afterwards: onnxruntime publishes wheels only up to CPython 3.14,
# so on a newer interpreter (Fedora 45 ships 3.15) `pip install .[ai]` aborts
# the ENTIRE install — leaving a bare venv and no working app. Verified live:
# on Fedora 45 `--ai` produced "Could not find a version that satisfies the
# requirement onnxruntime>=1.17" and the core package was never installed.
#
# NOT --quiet: a silent step that takes 2 minutes and prints nothing reads as
# "install.sh does nothing". Show pip's progress instead.
if ! $VENV_PY -m pip install --progress-bar off "$SCRIPT_DIR"; then
  echo "!! Core install failed — see the pip output above" >&2
  exit 1
fi

AI_OK=0
if [ "$WITH_AI" -eq 1 ]; then
  echo "==> Installing AI denoise (onnxruntime)"
  if $VENV_PY -m pip install --progress-bar off "onnxruntime>=1.17"; then
    AI_OK=1
  else
    cat >&2 <<'EOF'
!! onnxruntime could not be installed for this Python interpreter.
   onnxruntime ships wheels only up to CPython 3.14; this system's python3 is
   newer, so AI denoise is unavailable here. PulseForge itself is installed and
   works — every non-AI stage (gate, HPF, EQ, comp, limiter) is unaffected.
EOF
  fi
fi

# ── 4. Launcher wrapper on PATH ────────────────────────────────────────────
echo "==> Writing launcher $WRAPPER"
$SUDO mkdir -p "$BIN_DIR"
# NEVER write through a symlink. A common setup is
#     ~/.local/bin/pulseforge -> <repo>/pulseforge.sh
# (a dev symlinking the repo launcher onto their PATH). `tee "$WRAPPER"` would
# follow that link and overwrite the REPO file with this generated wrapper,
# silently destroying a tracked file — verified on the main PC, where it
# replaced all 89 lines of pulseforge.sh with this 4-line stub.
# Remove the link first so we replace the entry itself, not its target.
if [ -L "$WRAPPER" ]; then
  echo "    (replacing symlink -> $(readlink "$WRAPPER"))"
  $SUDO rm -f "$WRAPPER"
fi
$SUDO tee "$WRAPPER" >/dev/null <<EOF
#!/bin/sh
# PulseForge launcher (generated by install.sh) — runs from the venv so it
# never trips PEP 668 and never depends on which python3 is first on PATH.
exec "$VENV/bin/python" -m pulseforge.launch "\$@"
EOF
$SUDO chmod +x "$WRAPPER"

# ── 5. Desktop entry + icon (user install) ─────────────────────────────────
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
if mkdir -p "$DESKTOP_DIR" "$ICON_DIR" 2>/dev/null; then
  cp "$SCRIPT_DIR/pulseforge/Icon.png" "$ICON_DIR/pulseforge.png" 2>/dev/null || true
  cat > "$DESKTOP_DIR/pulseforge.desktop" <<EOF
[Desktop Entry]
Name=PulseForge
Comment=Virtual audio mixer with DSP mic processing for PipeWire
Exec=$WRAPPER
Icon=pulseforge
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Mixer;
Keywords=audio;mixer;pipewire;sound;microphone;
StartupNotify=true
StartupWMClass=pulseforge
EOF
  update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi

# ── 6. Prove it works ──────────────────────────────────────────────────────
echo ""
echo "==> Verifying the install"
"$VENV/bin/python" -c "import pulseforge, PySide6, numpy; print('   pulseforge imports OK; PySide6 + numpy present')" \
  || { echo "!! Verification failed — run the venv python manually to see why" >&2; exit 1; }

echo ""
echo "==> Done."
case ":$PATH:" in
  *":$BIN_DIR:"*) : ;;
  *) echo "    NOTE: $BIN_DIR is not on your PATH. Add it, e.g.:"
     echo "          echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc" ;;
esac
echo "    Launch with:  pulseforge"
echo "    Uninstall  :  ./install.sh --uninstall"
