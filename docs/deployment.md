# Deployment guide — hosting the backtester behind a prefix

Status: **the app is host-agnostic.** It serves its document root, assets,
WebSocket and API under one prefix taken from `BASE_PATH`, so the same build
works at `http://127.0.0.1:8000/`, at `https://host/backtester/`, or behind a
sub-path on any host, with **no HTML rewriting anywhere** — not in nginx, not in
a CDN. This document records what broke (for context), what the proxy must (and
must not) do, and how to verify it.

## What broke (root cause)

The failure is a **base-path mismatch**, not a routing bug in the app.

On 2026-12-28, opening `https://whisperdriver.com/backtester/` rendered the page
but the header chip read *"API: unreachable"* and every submit returned 404.
The page itself is a single HTML document served by FastAPI, so the browser had
no idea it was mounted under anything — every asset and every API URL in it was
**absolute**, i.e. resolved against the *domain root*, not `/backtester/`.

Concretely, at the time of the failure:

| What                                        | Where                          | Result under `/backtester/` |
|---------------------------------------------|--------------------------------|-----------------------------|
| API calls built as `` `${API_BASE}/api/...` `` with `API_BASE = ''` | `frontend/js/api.js` | `/api/auth/login` → nginx `try_files … =404` |
| WebSocket built as `` `${proto}//${host}/ws` `` | `frontend/js/api.js` | `/ws` → 404 |
| 12 `<script src="/static/…">`, 4 `<link href="/static/…">`, 1 `<img src="/static/…">` | `frontend/index.html` | fell through to the *other* app on the box |
| `<img src="/static/stockbotoLogo.png">` and the Plotly vendor script | `frontend/index.html` | same |
| Plotly is deliberately vendored, never CDN | `frontend/vendor/plotly-2.27.0.min.js` | a broken `/static` killed every chart |
| `app.mount("/static", …)` and `@app.get("/")` | `backend/main.py` | correct at root, prefix-ignorant |

So the page looked fine and every request beneath it failed. The fix that went
out first (`8cf4c1d`, `api.js` deriving a base from `document.baseURI`) made the
*new* build correct; the rest of the page stayed proxy-dependent. The commit that
followed (`3fcfceb`) converted the nginx sample from UTF-16LE to UTF-8. This
guide describes the completed design, in which the proxy only forwards.

## What the proxy does now (forward only)

`deploy-backtester.nginx.conf` is the file installed at
`/etc/nginx/sites-available/synthai` on the server. It forwards; it never
rewrites HTML:

- `location = /backtester` → `301 /backtester/` (the app redirects too)
- `location /backtester/` → `proxy_pass http://127.0.0.1:8100;` with the prefix
  **intact**, `proxy_redirect off`
- `location /backtester/static/` → forwards, `Cache-Control: no-cache`
- `location ^~ /backtester/ws` → forwards with upgrade headers
- `location = /backtester/favicon.ico` → the build's own favicon
- `location ^~ /api/` (bare) → a rollout fallback for a cached old build

The old `sub_filter` block (which rewrote four `/static/` spellings in the
served HTML so an old build kept working) is gone: it is fragile (a future asset
path not matching a pattern breaks silently, and it cannot fix a fetch or a
WebSocket built in JS). The committed copy was converted from **UTF-16LE**
(`ff fe` BOM) to plain UTF-8 in `3fcfceb` — nginx would choke on the BOM. Install
with `sudo cp … && sudo nginx -t && sudo systemctl reload nginx`.

## How the app owns the prefix

One source of truth, `settings.base_path` (env `BASE_PATH`), used by every
serving point:

### 1. Backend

`backend/config.py`

- `base_path: str = ""` (env `BASE_PATH`), normalised to no leading/trailing
  slash; `/` means the origin root. `base_or_root` is the prefix with its slash.
- `allowed_origins: str` (env `ALLOWED_ORIGINS`, comma-separated). The default is
  the localhost development pair; list the deployed origin.
- `reload: bool` (env `RELOAD`) for `python -m backend.main` only.
- `DATABASE_PATH` / `SECRET_KEY_FILE` / `MARKET_DATA_DIR` anchor to the
  repository root when relative, so starting from any directory finds the same
  database instead of silently creating a second one.

`backend/main.py`

- `app.root_path = _BASE_PATH`
- static assets mounted at `{_BASE_PATH}/static` and, as a rollout fallback,
  at bare `/static`
- the WebSocket registered at `/ws` and `{_BASE_PATH}/ws`
- `frontend/index.html` served through a template that injects
  `<base href="{{ base_href }}">` into `<head>`, replaced with
  `settings.base_or_root`; the prefixed document root is registered **after**
  every API route, so it cannot shadow `/backtester/api/…`
- `GET {BASE_PATH}` → `307` to `{BASE_PATH}/`

The browser then resolves every relative `/static/…` reference against the mount
directory (`<base>` covers the 17 absolute asset refs, including any generated in
JS templates), while the `fetch`/`WebSocket` calls in `api.js` keep using the
derived `API_BASE` (absolute), which `resolveBasePath()` picks up from the same
`<base>` tag. Mixing the two is deliberate: a `<base>` tag alone cannot fix a JS
fetch, and an absolute API base alone cannot fix a `<script src>`.

## Hosting checklist

1. `pip install -r requirements.txt`
2. `cp .env.example .env`, then set `BASE_PATH=/backtester`,
   `ALLOWED_ORIGINS=https://whisperdriver.com`, `PORT=8100`, keep `HOST=127.0.0.1`
3. `uvicorn backend.main:app` under systemd (or `python -m backend.main` with
   `RELOAD=true` for development — the reloader is off by default)
4. Install `deploy-backtester.nginx.conf`; it forwards with `proxy_redirect off;`
5. Verify: `/backtester/` 200, `/backtester/api/health` 200,
   `/backtester/static/js/api.js` 200, `/backtester/ws` 101

## How to know it is actually fixed

- `curl -s https://host/backtester/ | grep -o '<base [^>]*>'` shows
  `<base href="/backtester/">`, and **no** `sub_filter` is needed to make it work.
- Load `/backtester/?clean=1` in a browser with the network tab open: **zero**
  requests to the domain root, and the API chip reads reachable.
- Serve the same build on a second path (e.g. `/bt/`) with only `BASE_PATH`
  changed. If that works, hosting is genuinely decoupled.

## Known non-hosting defects found while investigating (now fixed)

- Production used `python -m backend.main`, whose uvicorn ran with `reload=True`
  and spawned a reloader subprocess — at best wasteful, at worst a second
  process fighting over `data/backtester.db`. `reload` now defaults off.
- `config.py` resolved `DATABASE_PATH`, `SECRET_KEY_FILE` and `MARKET_DATA_DIR`
  relative to the **current directory**; starting the server from any other
  directory silently created a fresh empty database. Relative paths are now
  anchored to the repository root.
- CORS was hardcoded to `http://localhost:*` / `http://127.0.0.1:*`; it now
  reads `ALLOWED_ORIGINS`. (Credentials are sent, so a public origin has to be
  named explicitly — a wildcard cannot be combined with credentials — but note
  that the UI itself makes only same-origin requests, so CORS headers are not
  what makes the public site work.)
