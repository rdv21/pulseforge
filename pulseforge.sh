#!/bin/bash
# PulseForge launcher
# Resolve symlink to find real script dir
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$SCRIPT_DIR"
export PYTHONPATH="$SCRIPT_DIR:${PYTHONPATH:-}"

# PulseForge spawns many short-lived threads/subprocesses (VU monitors,
# channel recorders). glibc otherwise creates a malloc arena per thread and
# never returns the memory to the OS; capping arenas stops the multi-GB
# RSS blowup and swap growth seen after the app runs for a while.
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-wayland}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"

# Launch path (P7 cutover, 2026-10-16): the QtWebEngine desktop host is the
# DEFAULT UI.  The QML ``ApplicationWindow`` path is retired from the launch
# path but NOT deleted — it is one env var / flag away:
#     PULSEFORGE_UI=qml pulseforge.sh      # old QML UI
#     python3 -m pulseforge.main           # same, directly
# Rollback of the whole cutover = put this line back to the QML exec.  See
# pf-redesign/P7-CUTOVER-REPORT.md.
exec python3 -m pulseforge.launch "$@"
