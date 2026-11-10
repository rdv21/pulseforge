# Decisions log

Human decisions that constrain the fixers. Append-only; each entry records the
finding(s) it governs, the choice, and the rationale.

---

## D-1 — Web control API exposure (governs PF-hardening-1)

**Decided:** 2026-11-10

**Choice:** *Localhost by default + opt-in LAN mode with authentication.*

The web control panel **must**:

1. Bind to `127.0.0.1` by default.
2. Expose the LAN interface **only** when explicitly enabled via config
   (e.g. `web.bind_host` / an `allow_lan` flag), never implicitly.
3. When LAN mode is on, require a token on **every** route and WebSocket
   handshake, and replace `Access-Control-Allow-Origin: *` with an allow-list.
4. Keep the current out-of-the-box experience (localhost, no login) unchanged
   for the common single-machine case, so existing users see no regression.

**Why:** the current binding (`0.0.0.0`, wildcard CORS, no auth) is a critical
exposure, but the project advertises "control from any device on your network".
The chosen option resolves the conflict without removing the feature.

**Constraint for fixers:** PF-hardening-1 stays `open`/`deferred` until a
dedicated auth **wave** picks it up. It is a security change spanning
`web_server.py`, `ui_host.py` and the web client handshake — do **not** fold it
into an unrelated fixer branch.

---

## D-2 — Protect the uncommitted UI-port work (context)

**Decided:** 2026-11-10

The 17.7k-line uncommitted working tree was checkpointed as one labelled commit
(`dca7393` on `feature/ui-port`) before the quality workstream started, so the
safety gate would rest on the real code rather than a stale commit. It also
already fixed a bridge bug the gate found on the older base
(`start_recording`/`stop_recording`).
