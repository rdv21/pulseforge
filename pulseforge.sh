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

# Raise the soft open-file limit toward the hard limit BEFORE exec.
#
# QtWebEngine's renderer processes leak /dev/shm file descriptors (one per
# leaked Chromium ``SharedImage``; the leaked entries are
# ``/dev/shm/.org.chromium.Chromium.*  (deleted)``).  A renderer inherits this
# shell's soft RLIMIT_NOFILE at fork, and the KDE autostart path started it at
# **1024** (the transient unit is created with ``LimitNOFILESoft=1024``), so
# the leak saturated the table after ~15 min.  The renderer then hit EMFILE:
# Chromium could not create shared memory ("Creating shared memory in
# /dev/shm/... failed: Too many open files"), the UI stopped accepting input,
# and the compositor read an uninitialized surface -> the titlebar painted as a
# blank white bar ("Attempt to read from an uninitialized SharedImage ...
# Initialized region: (0, 0, 0, 0)").  Verified on 2026-10-17: all three
# renderers pinned at 1024 fds with ~985 leaked shm fds each.
#
# Raising the soft limit does not fix the leak, but it moves the wall far
# enough away that a burst no longer freezes the UI.  Never lower a limit the
# service already set; only raise, and only up to the hard limit.
_pf_hard_nofile="$(ulimit -Hn 2>/dev/null || true)"
case "$_pf_hard_nofile" in
  unlimited)
    ulimit -n unlimited 2>/dev/null || true
    ;;
  ''|*[!0-9]*)
    : ;;  # unknown/odd value: leave the inherited limit alone
  *)
    if [ "$_pf_hard_nofile" -gt 1024 ]; then
      ulimit -n "$_pf_hard_nofile" 2>/dev/null || true
    fi
    ;;
esac
unset _pf_hard_nofile

# Resolve the Wayland socket instead of assuming "wayland-0".
#
# A session/compositor restart can bump the socket name (e.g. kwin_wayland
# comes back as "--socket wayland-1"), and a hardcoded "wayland-0" that no
# longer exists makes Qt fail its "wayland" platform-plugin load
# ("Could not load the Qt platform plugin \"wayland\" ... no Qt platform
# plugin could be initialized") and ABORT the whole process before any UI
# appears. Verified 2026-11-08: after a Plasma restart only wayland-1 existed,
# every launch SIGABRT'd, and wayland-1 initialised cleanly.
#
# Prefer an inherited value, then the lowest-numbered existing socket, then
# fall back to xcb if an X display is available. Never hardcode a name.
_pf_rt="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
_pf_wl=""
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -S "$_pf_rt/$WAYLAND_DISPLAY" ]; then
  _pf_wl="$WAYLAND_DISPLAY"
else
  for _pf_sock in "$_pf_rt"/wayland-*; do
    case "$_pf_sock" in *".lock") continue ;; esac
    [ -S "$_pf_sock" ] && { _pf_wl="$(basename "$_pf_sock")"; break; }
  done
fi
unset _pf_sock

if [ -n "$_pf_wl" ]; then
  export WAYLAND_DISPLAY="$_pf_wl"
  export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-wayland}"
else
  # No live Wayland socket: fall back to X (Xwayland/real X) rather than
  # aborting Qt platform init.
  export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-${DISPLAY:+xcb}}"
  : "${QT_QPA_PLATFORM:=xcb}"
fi
unset _pf_wl _pf_rt

# Launch path (P7 cutover, 2026-10-16): the QtWebEngine desktop host is the
# DEFAULT UI.  The QML ``ApplicationWindow`` path is retired from the launch
# path but NOT deleted — it is one env var / flag away:
#     PULSEFORGE_UI=qml pulseforge.sh      # old QML UI
#     python3 -m pulseforge.main           # same, directly
# Rollback of the whole cutover = put this line back to the QML exec.  See
# pf-redesign/P7-CUTOVER-REPORT.md.
exec python3 -m pulseforge.launch "$@"
