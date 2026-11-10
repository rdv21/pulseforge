# Independent verification — PF-hardening-1 (decision D-1)

**Verifier role:** adversarial, security focus (assume a bypass until proven otherwise)
**Worktree:** `/home/snow/.local/share/opencode/worktree/3746ed/fix-auth`
**Branch:** `fix/auth` @ `8c4ff13` (base `feature/ui-port` @ `b0785d6`; commits `7475771`, `8c4ff13`)
**Claim:** loopback by default; opt-in LAN (`config` / `--allow-lan`) requiring a token on
every HTTP route + WS handshake; CORS allow-list (no wildcard); client carries the token.
**Method:** read the diff, then drove a **real `ThreadingHTTPServer`** built from
`WebServer._make_handler()` with a **recording stub bridge** (proves pre-auth side effects),
plus raw-socket requests for odd methods/headers/paths. Environment: repo `.venv`
(Python 3.14.9), `make gate` green.

## Overall verdict: **PASS-WITH-NITS**

No authentication bypass found. Every request that would return data or perform a write
was rejected with `401` **before** any routing or bridge call. Default mode is unchanged.
The nits below are hardening/robustness items, not bypasses.

---

## 1) Bypass hunt (LAN mode, `host="0.0.0.0"`, token set) — **UPHELD** (no bypass)

All probes against `http://127.0.0.1:<port>`; server required the token.

| Probe | Result |
|---|---|
| `GET /` (no token) | `401` |
| `GET /api/status` (no token) | `401` |
| `GET /index.html`, `/js/core/api.js`, `/css/`, `/img/...` (no token) | `401` (static is gated too) |
| `HEAD /`, `OPTIONS /`, `PUT /`, `DELETE /`, `TRACE /`, `PATCH /`, `PROPFIND /` | `501 Unsupported method` (only `do_GET`/`do_POST` exist) — no body data |
| `GET /ws` upgrade (no token) | `401`, **not** `101` |
| `GET /ws?token=wrong` | `401` |
| `GET /?token=wrong`, `Authorization: Bearer wrong`, `X-Auth-Token: wrong` | `401` |
| `Authorization: Bearer` (empty) | `401` |
| `?token=`, `?token`, `?token=%00` | `401` |
| `Bearer <TOKEN upper-cased>` (case) | `401` |
| `X-Auth-Token: "   "` / `Bearer  ` (whitespace only) | `401` |
| Path traversal `/../etc/passwd`, `/..%2f..%2fetc/passwd`, `/%2e%2e/...`, `/js/../../etc/passwd`, `/....//etc/passwd` | `401` (auth precedes the check; authenticated `..` → `403`, encoded → `404`) |
| No-`Host` HTTP/1.1, absolute-form URI `GET http://evil.example/api/status` | `401` |
| Valid `Authorization: Bearer <tok>` / `X-Auth-Token: <tok>` / `?token=<tok>` | `200` |
| Valid `GET /ws?token=<tok>` | `101 Switching Protocols` |

**Pre-auth side-effect proof (recording bridge):**
`POST /api/soundboard/play`, `/api/config/set`, `/api/clip/load?path=/etc/hosts`,
`/api/soundboard/tab/add` each returned `401` with **`bridge calls delta = 0`**.
The same POST with a valid `Authorization: Bearer <tok>` reached the bridge
(delta > 0), confirming the auth gate — not a missing route — produced the 401.

Auth is enforced in `do_GET` and `do_POST` (`_authorized()` first), and re-checked in
`_handle_websocket()`. `_serve_static` / `_handle_api` are reachable **only** from those
two methods`@`after the check. **No unauthenticated read or write found.**

`401` bodies are a fixed `{"ok": false, "error": "unauthorized"}` — no data leak.

## 2) Default-mode regression — **UPHELD**

Fresh/loopback config (`web.allow_lan=false`):
- `WebServer._host == "127.0.0.1"`, `_auth_required is False`, `_token == ""`.
- `GET /` → `200` with the real panel HTML; `GET /?token=<anything>` also `200` (token ignored).
- No `Set-Cookie` planted in default mode.

**`ui_host` URLs are byte-identical to the base.** I loaded `b0785d6` and `HEAD`
`ui_host.py` side-by-side and diffed `build_qml()` output for `win_cfg={}`,
`{scale:100}`, and `{remember:True, geometry:{...}}` — **identical in all three**
(len 13232 / 13257). Fresh config yields no token, so `?standalone=1`,
`?popout=1#clip|mic|sb` are exactly as before.

**`make gate` unchanged and green.** `Makefile` and `pyproject.toml` are **not touched**
by the two commits; `make gate` (ruff + smoke-static + pytest + eslint + qmllint) passed,
`84 passed`. `pytest tests/test_web_auth.py -q` → `11 passed`.

## 3) Token handling — **UPHELD**

- `generate_web_token()` = `secrets.token_urlsafe(32)` → CSPRNG, 256-bit, URL-safe
  (observed 43 chars, `[A-Za-z0-9_-]`).
- `ensure_web_token()` persists to `web.token` in `config.json`; two calls returned the
  **same** value and the file contained it → **stable across restarts**. No token is
  invented in default (loopback) mode.
- **Constant-time & non-ASCII safe:** `hmac.compare_digest(supplied.encode("utf-8"),
  token.encode("utf-8"))` in try/except. A non-ASCII token (`"paß"`) round-tripped via
  `%C3%9F` (200 for the match, 401 for `%ff%fe`), **no `500`/raise**.
- Brute force: no rate-limit, but 256 bits is not brute-forceable. Noted only.

## 4) The `pf_token` session cookie — **UPHELD** (mechanism), **SUSPECT** (CSRF/cleartext, see Nits)

- Planted **only** when a *valid* `?token=` arrives while auth is required:
  `Set-Cookie: pf_token=<token>; Path=/; SameSite=Strict; HttpOnly`.
  Flags observed: `HttpOnly ✔`, `SameSite=Strict ✔`, `Secure ✘`, **no `Domain`** (host-only).
- It authenticates token-less **subresource** requests (a `<script>` cannot set headers):
  `GET /js/core/api.js` with `Cookie: pf_token=<tok>` → `200`; wrong cookie → `401`;
  `pf_token=<tok>x` → `401` (cookie value is **validated equal** to the configured token,
  via `unquote()` → `_token_ok`).
- An attacker/site cannot *read* it (`HttpOnly`) and cannot *set* it (only the server
  emits it, only for a valid token). Because `Domain` is absent, a `?token=` landing on a
  foreign host would persist the cookie to **that** host only — but that requires the real
  token, which the attacker does not have.
- **CSRF angle (the one real residual):** the server performs **no Origin/Referer check**
  and has **no CSRF token** on state-changing routes; auth is purely "is the token present
  and valid". A cross-origin `POST` carrying the cookie was accepted (`200`) when I sent it
  with `Origin: http://evil.example`. In a browser this is **mitigated by
  `SameSite=Strict`** for true cross-site requests, but *not* for same-site requests
  (same registrable domain — for an IP panel, another port on the **same host**) and not
  for browsers/agents that ignore `SameSite`. See Nits.

## 5) CORS — **UPHELD**

- No `*` anywhere: `grep` for `Access-Control-Allow-Origin` finds only the echo sites;
  there is no wildcard literal in the code.
- `_cors_origin()` returns loopback origins (`127.0.0.1`/`localhost`/`::1`) verbatim,
  a configured `web.allowed_origins` origin only in LAN mode, else `None`.
  Verified: `Origin: http://evil.example` → **no ACAO header** on both `200` and `401`;
  `Origin: http://127.0.0.1:9` → echoed, never `*`.
- Header-injection via the echoed `Origin` was attempted (`…\r`, `…%0d%0a…`) — the request
  parser strips CR and does not decode `%0d%0a`, so **no response splitting**.
- Default localhost mode still works (same-origin needs no ACAO).

## 6) Client — **UPHELD**

- `api.js`: `TOKEN` is `""` unless `?token=` is present (then also cached in
  `sessionStorage`); `authHeaders()` returns `null` → **no header when no token**, and
  `{"Authorization": "Bearer <tok>"}` when present. Only one `fetch()` exists and it goes
  through `call()`, which applies the header.
- `ws.js` appends `?token=<enc>` to `/ws` **only when a token exists**.
- Leak surfaces (nit-level): the token appears in the **page URL** (`?token=`), i.e. in
  browser history and any `Referer` (no `Referrer-Policy` set) and in `sessionStorage`
  (readable by same-origin JS/XSS). The panel loads **no** external resources (`grep` found
  none), so third-party `Referer` leakage is not presently reachable. The server suppresses
  request logging (`log_message` is a no-op), so the token is **not** logged server-side.

## 7) Gate / tests — **UPHELD**

- `make gate`: `All checks passed!` … `gate passed`; pytest `84 passed`.
- `pytest tests/test_web_auth.py -q`: `11 passed`.
- No gate rule weakened — `Makefile`/`pyproject.toml` untouched; the only test change is the
  **addition** of `tests/test_web_auth.py`. The added tests are substantive (they assert
  401/200, WS-401, cookie planting + flags, and origin-specific CORS), not tautologies.

---

## Must-fix nits

Ranked, all non-blocking for the security claim but worth follow-up:

1. **CSRF: no Origin/Referer validation and no CSRF token on writes** (SUSPECT, low).
   Cookie auth is protected in browsers only by `SameSite=Strict`; a page served from a
   *different port on the same host* (same site for an IP origin) can issue authenticated
   `POST`s, as can clients that ignore `SameSite`. Cheap fix: reject state-changing requests
   when `Origin` is present and not in the allow-list (or require the Bearer header, not the
   cookie, for `POST`).
2. **Token in cleartext / in URLs.** `?token=` is exposed in history+Referer, the cookie
   lacks `Secure`, and `config.json` (holding `web.token`) is written mode `0644` — readable
   by other local users. Acceptable for a LAN HTTP tool, but document it and consider
   `Referrer-Policy: no-referrer` and stricter config perms.
3. **`--allow-lan` greedily eats the next non-dash token** (`_pop_lan_flag`): e.g.
   `pulseforge --allow-lan 1.2.3.4` is intended, but `… --allow-lan qml` silently becomes
   `bind_host="qml"` and drops the token from argv. Parse only `--allow-lan=<host>` or an
   explicit `--lan-host=`.
4. **In-memory token mismatch on persistence failure** (`ensure_web_token` fallback vs
   `ensure_web_token` re-called in `ui_host._web_auth_token`): if `config.json` is not
   writable, the server and the host URL can each mint a *different* random token, so the
   LAN panel loads but every request 401s. Fail-closed (no exposure), but the LAN feature
   silently breaks — surface the failure.
5. **CORS allow-list is ineffective for header-authenticated cross-origin calls:** `OPTIONS`
   → `501` and no `Access-Control-Allow-Methods/Headers`/`Allow-Credentials`, so a browser
   preflight for an `Authorization`-bearing request fails. Same-origin panel is unaffected;
   note it so nobody assumes a configured origin can make authenticated XHR.

## Evidence / commands

```
.venv/bin/python /tmp/opencode/attack.py    # raw method/token/path/CORS/cookie matrix
.venv/bin/python /tmp/opencode/attack2.py   # pre-auth side-effect proof, CSRF, token props, ui_host
.venv/bin/python /tmp/opencode/attack3.py   # no-Host, absolute-URI, //ws, WS 401, authed traversal
.venv/bin/python /tmp/opencode/attack4.py   # Origin header-injection attempts (no splitting)
.venv/bin/python /tmp/opencode/cmp_ui.py    # base-vs-head build_qml byte comparison
make gate ; .venv/bin/python -m pytest tests/test_web_auth.py -q
```

---

# Re-verification (pass 2 — final)

**New commit:** `a661ba1` "harden(web): CSRF, no-referrer, 0600 config, arg-parse, token source, preflight"
**Re-attacked with:** the same real-`ThreadingHTTPServer` + **recording stub bridge** harness
(`/tmp/opencode/attack5.py`), plus the pass-1 hunts (`attack.py`, `attack3.py`).
**Overall verdict: PASS.** No auth bypass, no default-mode regression. All 5 prior nits are
fixed; the two residual observations below are NOT reachable bypasses.

## Nit-by-nit verdict

### Nit 1 — CSRF on writes: **FIXED**
`do_POST` now runs `_write_origin_ok()` after `_authorized()`; `_auth_source` records
`bearer|header|query|cookie`. Rule: ambient creds (cookie/query) may write only **exact
same-origin** (`urlsplit(origin).netloc == Host`, so a different port is rejected); explicit
`Bearer`/`X-Auth-Token` may write from an allow-listed origin (`_cors_origin != None`).

| POST (`/api/soundboard/play`), recording bridge | Status | bridge delta |
|---|---|---|
| cookie + `Origin: http://evil.example` | `403` | **0** |
| cookie + same host **different port** | `403` | **0** |
| cookie + cross-origin **Referer** (no Origin) | `403` | **0** |
| cookie + **same** origin | `200` | 1 |
| cookie + **no Origin/Referer** | `200` | 1 |
| cookie + same-origin Referer | `200` | 1 |
| `?token=` + evil origin | `403` | 0 |
| `?token=` + same origin | `200` | 1 |
| `Bearer` + evil origin | `403` | **0** |
| `Bearer`/`X-Auth-Token` + allow-listed origin | `200` | 1 |
| `Bearer` + no Origin | `200` | 1 |
| no token + evil origin | `401` | 0 |

Blocked writes never reach the bridge. Default (no-auth) mode still POSTs fine from
same-origin and from a no-Origin agent; a **cross-origin** POST in default mode is now
`403` (additional hardening, not a regression — the panel is same-origin). No GET route
mutates: every write route is a separate `... and method == "POST"` branch (spot-checked
`/api/apps`, `/api/mixer/channel`, `/api/settings/sound-folder`, `/api/soundboard/{tabs,
output,main-mix}` — GET branches are reads).

### Nit 2 — Security headers + cookie flags: **FIXED**
`Referrer-Policy: no-referrer` + `X-Content-Type-Options: nosniff` are present on **every**
response tested — `200`, `401`, `403`, `404`, `500`, and `OPTIONS 204` (via the
`end_headers` override; `send_error` paths inherit it).
Cookie: plain HTTP → `pf_token=…; Path=/; SameSite=Strict; HttpOnly` (no `Secure`);
with `X-Forwarded-Proto: https` → adds `; Secure`. `HttpOnly`+`SameSite=Strict` always set.

### Nit 3 — `--allow-lan` arg parsing: **FIXED**
`_pop_lan_flag`: bare `--allow-lan`/`--lan` take **no** host and leave the next token in
argv (`["--allow-lan","qml"] → (True, None), argv=["qml"]`); host is only taken from
`--allow-lan=H`, `--lan=H`, `--lan-host=H`, or `--lan-host H`.

### Nit 4 — single token source: **FIXED**
With persistence forced to fail (`update_config` raises `OSError`, `_GENERATED_WEB_TOKEN`
reset), `ensure_web_token()` returned the **same** 43-char token on repeated calls and
`ui_host._web_auth_token()` returned the **same** value → server and host URL agree, no
self-inflicted 401. `WebServer.__init__` now **fails closed with a warning** instead of
minting a second token.

### Nit 5 — CORS preflight: **FIXED**
`do_OPTIONS` (no auth required — a preflight cannot carry the token) returns:
allow-listed origin → `204` + `Access-Control-Allow-Origin: <origin>`,
`Allow-Methods: GET, POST, OPTIONS`, `Allow-Headers: Authorization, Content-Type, X-Auth-Token`,
`Max-Age: 600`; non-listed or no origin → bare `204` with **no** CORS headers and **no body**.
`OPTIONS` never routes to the API: `OPTIONS /api/soundboard/play?token=<tok>` → `204`,
**bridge delta 0**; it cannot reach a real resource or leak data.

### Full original bypass hunt (re-run on `a661ba1`): **still UPHELD**
`GET /`, `/api/status`, `/index.html`, `/js/core/api.js` (no token) → `401`; `/ws` no/wrong
token → `401`; `HEAD`/`PUT` → `501`; traversal → `401` (authed → `403`/`404`); empty/case
token → `401`; valid `?token=`/Bearer → `200`. No-Host, absolute-URI, `//ws`, whitespace
creds → `401`. **No unauthenticated read or side effect found.**

### Default-mode regression: **none**
Fresh/loopback: `_host=127.0.0.1`, `_auth_required=False`, `GET /` → `200`, **no
`Set-Cookie`**, headers present; same-origin and no-Origin POSTs reach the bridge.
Pass-1 `build_qml` byte-identity result (base vs `HEAD`) still holds — the only `ui_host`
change vs pass-1 is none (no new edits). Worktree left clean.

### Gate / tests
`make gate` → **`gate passed`**, pytest **94 passed** (was 84; `test_web_auth.py` now 21).
`Makefile`/`pyproject.toml` untouched.

## Residual observations (non-blocking, NOT bypasses)
- **Explicit `Bearer` from any loopback origin is accepted** (`_cors_origin` always
  allow-lists `127.0.0.1`/`localhost`/`::1`). This requires possessing the secret token, so
  it is not a CSRF vector; the ambient-credential path correctly requires exact same-origin.
- **Cookie is not `Secure` on plaintext-HTTP LAN** and the token travels in `?token=`
  (history/Referer). Mitigated by `Referrer-Policy: no-referrer`; still cleartext on the
  wire — document as a known LAN-HTTP limitation (TLS out of D-1 scope).
- Verified `config.json` and `app-routing.json` are written mode **`0600`**.

```text
/tmp/opencode/attack5.py   # pass-2: CSRF matrix, headers, preflight, token source, bypass hunt
make gate ; .venv/bin/python -m pytest tests/test_web_auth.py -q   # 94 / 21 passed
```

**Final: PASS.**
