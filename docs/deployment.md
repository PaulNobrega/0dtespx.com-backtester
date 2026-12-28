# Deployment guide — hosting the backtester behind a prefix

Status: **the app is not host-agnostic yet.** It is wired for exactly one place:
served at the root of its own origin. Mounting it under a path prefix (the
production arrangement, `https://whisperdriver.com/backtester/`) only worked
because nginx rewrote the served HTML. This document lists what broke, what is
currently holding it together, and the small change set that makes any host work.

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
out first (`api.js` deriving a base from `document.baseURI`) made the *new* build
correct. It did **not** simplify hosting, because the HTML and the backend still
assume root.

## Current production arrangement (what holds it together now)

`deploy-backtester.nginx.conf` is the file installed at
`/etc/nginx/sites-available/synthai` on the server. It is, in effect, a
compensation layer for every absolute path above:

- `location /backtester/` → `proxy_pass http://127.0.0.1:8100/;` (strips the prefix)
- `location /backtester/static/` → proxies to `/static/`, `Cache-Control: no-cache`
- `location ^~ /api/` and `location ^~ /ws` → bare spellings, for a still-cached old build
- `location ^~ /backtester/ws` → `rewrite … /ws` + upgrade headers
- `location = /backtester/favicon.ico` → the build's own favicon
- **`sub_filter` rewriting four `/static/` spellings in the served HTML**

That `sub_filter` block is the part to be removed. It patches the served HTML
for a browser that has loaded the *old* JS; it is the reason the four
`/static/…` spellings in `index.html` keep working after the `api.js` fix, and it
is fragile: it rewrites text, so an asset path introduced in a future template
that does not match one of the four patterns silently breaks, and it cannot fix
a fetch or a WebSocket built in JS.

Also note the committed copy of that file was **UTF-16LE** (`ff fe` BOM) — nginx
would choke on it if installed verbatim from the repo. It is being committed as
plain UTF-8; install with `sudo cp … && sudo nginx -t && sudo systemctl reload nginx`.

## What needs to change for universal deployment

One idea: **the app should own its mount prefix; the proxy should only forward.**
Then the same build works at `http://127.0.0.1:8000`, at
`https://host/backtester/`, or behind a sub-path on any host, with no HTML
rewriting anywhere.

### 1. Backend: one source of truth for the prefix

`backend/config.py`

- Add `base_path: str = ""` (normalise a stray `"/"` to `""`; keep no trailing
  slash). Exposed as env `BASE_PATH`.
- Add `allowed_origins: list[str]` (comma-separated `ALLOWED_ORIGINS`); the
  existing CORS list is hardcoded to `http://localhost:*` / `http://127.0.0.1:*`,
  which is wrong for a public origin. Because `allow_credentials=True`,
  Starlette returns the *exact* origin, so a named host is required.

`backend/main.py`

- `_BASE_PATH = settings.base_path`
- Mount static assets at `{_BASE_PATH}/static` **and** at `/static` (bare, so an
  already-cached page keeps working during a rollout).
- `@app.get("/")` and `@app.get(f"{_BASE_PATH}/")` both serve `index.html`.
- `app.root_path = _BASE_PATH` so generated URLs (docs, redirects) carry the prefix.
- Register the WebSocket twice: `@app.websocket("/ws")` and
  `@app.websocket(f"{_BASE_PATH}/ws")`.
- Do **not** mount a prefixed copy of the API. `proxy_pass … /` already strips
  the prefix, and duplicating 37 routes invites the two sets to drift.

### 2. Frontend: render the `<base>` tag

This is the smallest single change and it fixes all 17 absolute references at
once, including the ones generated inside JS templates.

Serve `frontend/index.html` through a template that injects, in `<head>`:

```html
<base href="{{ base_href }}">
```

with `base_href = f"{settings.base_path}/"` (or `"/"` when unset). The browser
then resolves every relative reference against the mount directory, and the
existing `resolveBasePath()` in `api.js` picks the same prefix up via
`document.querySelector('base[href]')`. The 13 `<script>` and 4 `<link>` tags
can then be written `/static/…` as they are now — with `<base>` present, that is
correct; without it, it is the bug.

Caveat to state plainly: `<base>` applies to *relative* URLs only. The
`fetch`/`WebSocket` calls in `api.js` must keep using the derived `API_BASE`
(absolute), which they already do. Mixing the two is what makes this work, and
the reason a `<base>` tag alone is not the whole fix.

### 3. Proxy: forward, never rewrite

`location /backtester/ { proxy_pass http://127.0.0.1:8100/; }` plus
`location /backtester/ws` with upgrade headers (or let the app serve
`/backtester/ws` itself). Drop every `sub_filter` line. Keep `no-cache` on
`/backtester/static` during rollouts only — an edge cache holding an older
revision of `api.js` is what made the first fix look like it had done nothing.

## The live contract (measured, not assumed)

This is the server's *current* serving contract, which is why the arrangement is
brittle. Against the app directly on `127.0.0.1:8100`:

```
/                       -> 200      /api/health            -> 200
/backtester/            -> 404      /backtester/api/health -> 404
/static/js/api.js       -> 200
```

The app serves **only the bare paths**. Nothing prefixed exists, so the public
`/backtester/…` URLs are entirely the proxy's doing — and the unit's own
`uvicorn backend.main:app` has no `BASE_PATH`, no `--root-path`, and the `.env`
sets neither `BASE_PATH` nor `ALLOWED_ORIGINS` (it carries `HOST`/`PORT`/
`USE_MOCK` only). Replacing that nginx block with a plain pass-through, or
moving to another host, drops the site.

## Hosting checklist

1. `pip install -r requirements.txt`
2. `cp .env.example .env`, then set `BASE_PATH=/backtester`,
   `ALLOWED_ORIGINS=https://whisperdriver.com`, `PORT=8000`, keep `HOST=127.0.0.1`
3. `python -m backend.main` (or a systemd unit) — no `--root-path` needed,
   the app publishes it
4. Proxy passes `/backtester/` **with** `proxy_redirect off;` so the app's own
   redirects are not rewritten a second time
5. Verify: `/backtester/` 200, `/backtester/api/health` 200,
   `/backtester/static/js/api.js` 200, `/backtester/ws` 101

## How to know it is actually fixed

- `curl` the page and confirm it contains `<base href="/backtester/">` and **no**
  `sub_filter` is needed to make it work.
- Load `/backtester/?clean=1` in a browser with the network tab open: **zero**
  requests to the domain root, and the API chip reads reachable.
- Serve the same build on a second path (e.g. `/bt/`) with only `BASE_PATH`
  changed. If that works, hosting is genuinely decoupled.

## Known non-hosting defects found while investigating (not fixed here)

- `backend/main.py`'s `__main__` block runs uvicorn with `reload=True`, which
  spawns a reloader subprocess. Under a systemd unit that is at best wasteful
  and at worst a second process fighting over `data/backtester.db`. Production
  should use `uvicorn backend.main:app` directly.
- `config.py` resolves `DATABASE_PATH`, `SECRET_KEY_FILE` and `MARKET_DATA_DIR`
  relative to the **current directory**, not the repo root. Starting the server
  from any other directory silently creates a fresh empty database. On the
  server the unit's `WorkingDirectory` masks this.
