# pyrouter

`pyrouter` is a production-usable `aiohttp` reverse proxy that keeps user-visible URLs under `/X-My-Backend/def/...` while routing traffic to hidden localhost backends.

It implements:
- Linux-user login via PAM
- Built-in `def` routes for login/home/logout/static/tracker WebSocket
- HTTP and WebSocket reverse proxying to multiple localhost backends from `ports.ini`
- HTML injection for browser patching and per-tab backend selection UI
- Hidden backend selection using header + rewritten WebSocket path + disconnect-event fallback heuristic
- Installation to `/opt/pyrouter` with pyenv/venv + systemd

## Architecture Summary

Visible browser flow remains under:
- `/X-My-Backend/def/login`
- `/X-My-Backend/def/home`
- `/X-My-Backend/def/...`

Routing backend resolution uses exactly three mechanisms:

1. Explicit header: `X-My-Backend: <backend_id>`
2. Explicit rewritten WebSocket path: `/X-My-Backend/<backend_id>/<original_path>`
3. Fallback heuristic for requests without header/path hint: consume latest qualifying **tracking-WebSocket DISCONNECT** event for same authenticated user/session within configured time window

Important: fallback uses DISCONNECT events only, never CONNECT.

## PAM Authentication

- Login page: `GET /X-My-Backend/def/login`
- Login submit: `POST /X-My-Backend/def/login`
- Home: `GET /X-My-Backend/def/home`
- Logout: `GET|POST /X-My-Backend/def/logout`

Auth details:
- Uses `python-pam` directly (no shelling out passwords)
- Successful login stores Linux username in session
- Login success/failure logged with username and client IP
- Passwords are never logged
- Basic CSRF token on login form

## Session/Cookies

Server-side opaque session IDs are used.

Cookie defaults:
- `HttpOnly`
- `SameSite=Lax`
- `Secure=false` by default (configurable via env)

Session state includes:
- authenticated Linux username
- session ID for tracking correlation
- last backend hint (used only as tracker disconnect metadata fallback)

## ports.ini Format

The proxy reads `ports.ini` dynamically (mtime-based reload):

```ini
[ports]
def=5900
matlabservice=5151
pythonserver=7001
otherservice=8123
```

- `def` is the proxy namespace, not proxied upstream content
- Any missing backend ID returns 404
- Unavailable mapped backend returns 502
- Reload events are logged

## Built-in def Routes

Implemented directly in the app:
- `GET /X-My-Backend/def/login`
- `POST /X-My-Backend/def/login`
- `GET /X-My-Backend/def/home`
- `GET|POST /X-My-Backend/def/logout`
- `GET /X-My-Backend/def/static/...`
- `GET /X-My-Backend/def/tracker-ws`
- `GET /X-My-Backend/def` and `/X-My-Backend/def/` redirect to login/home based on auth

## HTML Injection Behavior

For proxied `text/html` responses only, pyrouter injects a script + overlay that:

- Shows logged-in user and current backend
- Provides per-tab backend selector UI (stored in `sessionStorage`)
- Monkeypatches `fetch` to send `X-My-Backend`
- Monkeypatches `XMLHttpRequest` to send `X-My-Backend`
- Monkeypatches `WebSocket` to rewrite same-origin URLs to `/X-My-Backend/<backend>/...`
- Opens and maintains tracker WebSocket at `/X-My-Backend/def/tracker-ws`

Notes:
- Browser-visible page URL is not rewritten to expose backend ID
- Only same-origin WebSocket URLs are rewritten
- Cross-origin WebSockets are left untouched

## Tracking WebSocket and Disconnect Heuristic

Tracker WebSocket purpose:
- represent tab/page hidden backend association
- generate DISCONNECT events during reload/navigation/tab-close

On tracker disconnect, pyrouter stores in memory:
- username
- session ID
- backend_id
- disconnect timestamp
- consumed flag

Fallback routing logic for plain requests without header/path hint:
- find latest unconsumed record for same username + session ID
- ensure record age is within `PYROUTER_DISCONNECT_WINDOW_SECONDS` (default 10)
- consume it and route request to that backend
- if no qualifying record, redirect safe GET/HEAD requests to home (or return 400 for non-idempotent requests)

## Reverse Proxy Behavior

Supports:
- HTTP: GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS
- WebSocket upgrade and bidirectional frame forwarding

Preserves:
- query strings
- status codes
- response bodies
- non-hop-by-hop headers

Adds upstream headers:
- `X-Authenticated-Linux-User`
- `X-Forwarded-Backend`
- `X-Forwarded-For`
- `X-Forwarded-Proto`
- `X-Forwarded-Host`

## Install (to /opt/pyrouter)

From project root:

```bash
sudo ./install-service.sh
```

Installer does:
1. creates `/opt/pyrouter`
2. copies files there
3. preserves existing `/opt/pyrouter/ports.ini`
4. creates `ports.ini` from example if missing
5. creates/updates virtualenv using `pyenv` Python if available, otherwise `python3 -m venv`
6. installs dependencies
7. installs `/etc/systemd/system/pyrouter.service`
8. runs daemon-reload, enable, restart

## Service Management

```bash
sudo systemctl status pyrouter.service
sudo systemctl restart pyrouter.service
sudo journalctl -u pyrouter.service -f
```

Default bind: `0.0.0.0:5900`

## Configuration (Environment)

Common variables:
- `PYROUTER_HOST` (default `0.0.0.0`)
- `PYROUTER_PORT` (default `5900`)
- `PYROUTER_PORTS_FILE` (default `ports.ini`)
- `PYROUTER_COOKIE_SECURE` (`true|false`, default `false`)
- `PYROUTER_COOKIE_SAMESITE` (default `Lax`)
- `PYROUTER_DISCONNECT_WINDOW_SECONDS` (default `10`)
- `PYROUTER_UPSTREAM_TIMEOUT_SECONDS` (default `120`)

## Example Usage Flow

1. Open `http://HOST:5900/X-My-Backend/def/login`
2. Login with Linux credentials (PAM)
3. Redirected to `/X-My-Backend/def/home`
4. Navigate into app pages (still under def-visible flow)
5. Injected overlay selects tab-local backend in `sessionStorage`
6. Fetch/XHR include `X-My-Backend` automatically
7. Same-origin app WebSockets are hidden-rewritten to `/X-My-Backend/<backend>/...`
8. Tracker WebSocket disconnects on full navigation and records backend hint
9. Next plain request without header can consume latest qualifying disconnect event for routing

## Limitations / Heuristic Race Conditions

The disconnect-based fallback is intentionally heuristic and can race:
- Multiple fast navigations can consume/displace hints unexpectedly
- Session-level correlation (not strict tab identity) can mis-associate tabs under high concurrency
- If tracker disconnect is delayed/missed, plain requests may fall back to home

This behavior is expected for this architecture.

## Adding/Removing Backends

Edit `/opt/pyrouter/ports.ini`:

```ini
[ports]
def=5900
pythonserver=7001
newservice=9001
```

No app restart is required; changes are picked up dynamically on next request.
