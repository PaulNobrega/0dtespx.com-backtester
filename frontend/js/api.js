/**
 * API client for backend communication
 */

/**
 * Directory this page is served from, without a trailing slash.
 *
 * The app may live behind a path prefix (deployed publicly at
 * `/backtester/`); every endpoint below is absolute (`/api/...`), so without
 * the prefix the browser asked the DOMAIN ROOT for `/api/auth/login` and got
 * nginx's `try_files ... =404` -- the login form rendered but every submit
 * returned 404 while the server was perfectly healthy.
 *
 * Derived from the document rather than configured, so the same build works
 * both mounted under a prefix and served at `/`. A <base> tag wins when
 * present because it is authoritative for relative resolution.
 */
function resolveBasePath() {
    try {
        const baseTag = document.querySelector('base[href]');
        if (baseTag) return new URL(baseTag.getAttribute('href'),
                                    window.location.href).pathname.replace(/\/+$/, '');
        if (document.baseURI) {
            return new URL('.', document.baseURI).pathname.replace(/\/+$/, '');
        }
    } catch (error) {
        console.warn('api: could not derive the base path; using root.', error);
    }
    return '';
}

const API_BASE = resolveBasePath();
if (API_BASE && !window.__synthaiApiBaseLogged) {
    window.__synthaiApiBaseLogged = true;
    console.debug(`api: serving under '${API_BASE}'`);
}

class ApiClient {
    /**
     * Readable text for a FastAPI error ``detail``: a string, or a list of
     * ``{loc, msg}`` validation items (CONTRACT.md: render both shapes).
     */
    static formatErrorDetail(detail, status, { fieldLabel = null } = {}) {
        if (detail === undefined || detail === null || detail === '') return `HTTP ${status}`;
        if (typeof detail === 'string') return detail;
        if (Array.isArray(detail)) {
            // Pydantic messages such as "Input should be 'maximize' or 'minimize'"
            // do not name the field, so the location always leads the line.
            return detail.map((item) => {
                if (item && typeof item === 'object') {
                    const parts = Array.isArray(item.loc)
                        ? item.loc.filter((part) => !['body', 'query', 'path'].includes(part))
                        : (item.loc ? [item.loc] : []);
                    let loc = parts.join('.');
                    if (loc && typeof fieldLabel === 'function') {
                        const label = fieldLabel(parts);
                        if (label) loc = `${loc} (${label})`;
                    }
                    const msg = item.msg || item.message || JSON.stringify(item);
                    return loc ? `${loc}: ${msg}` : msg;
                }
                return String(item);
            }).join('\n');
        }
        if (typeof detail === 'object') {
            return detail.msg || detail.message || JSON.stringify(detail);
        }
        return String(detail);
    }

    /**
     * JSON.parse that remembers, per object, the source spelling of numbers
     * JavaScript would re-serialise differently (``5.0`` becomes ``5``). The map
     * is a non-enumerable property, so it never leaks into payloads; see
     * ``rawNumbersOf``. Engines without JSON.parse source access parse normally.
     */
    static parseJson(text) {
        return JSON.parse(text, function reviver(key, value, context) {
            if (typeof value === 'number' && context && typeof context.source === 'string'
                && context.source !== JSON.stringify(value) && this && typeof this === 'object') {
                if (!Object.prototype.hasOwnProperty.call(this, ApiClient.RAW_NUMBERS)) {
                    Object.defineProperty(this, ApiClient.RAW_NUMBERS, { value: {}, enumerable: false });
                }
                this[ApiClient.RAW_NUMBERS][key] = context.source;
            }
            return value;
        });
    }

    /** Source spellings recorded by ``parseJson`` for an object's own number fields. */
    static rawNumbersOf(obj) {
        return (obj && obj[ApiClient.RAW_NUMBERS]) || {};
    }

    /**
     * ``quiet``: do not log a failure to the console (for expected answers
     * such as 401 from /api/auth/user while logged out, or 404 from an
     * endpoint an older backend lacks). The error is still thrown.
     *
     * Otherwise a 4xx answer is logged as a warning only: it is the backend
     * refusing a request (422, 409, 401...), which every caller shows in a
     * dialog or status line. Network failures and 5xx answers stay errors.
     *
     * ``timeoutMs``: give up on a request that has not fully answered by
     * then (a stalled connection, a stuck backend request). It fails with an
     * Error named "TimeoutError" (no ``status``): a transient failure the
     * caller may retry, unlike a cancellation (AbortError).
     */
    async request(endpoint, options = {}, { raw = false, quiet = false, timeoutMs = 0 } = {}) {
        const url = `${API_BASE}${endpoint}`;
        let body = options.body;
        // A plain object body is serialized here so callers can pass structured
        // payloads; strings are assumed to already be JSON.
        if (body && typeof body !== 'string') {
            try {
                body = JSON.stringify(body);
            } catch (error) {
                throw new Error(`Cannot serialize request body: ${error.message}`);
            }
        }
        const config = {
            headers: {
                'Content-Type': 'application/json',
                ...options.headers,
            },
            method: options.method || 'GET',
            ...(body !== undefined ? { body } : {}),
            // An AbortSignal lets a caller cancel a request it no longer needs.
            ...(options.signal ? { signal: options.signal } : {}),
        };
        // The deadline aborts through a signal of its own that also follows
        // the caller's (no AbortSignal.any / AbortSignal.timeout needed).
        let timer = null;
        let timedOut = false;
        if (timeoutMs > 0) {
            const deadline = new AbortController();
            const outer = options.signal;
            if (outer && outer.aborted) deadline.abort(outer.reason);
            else if (outer) outer.addEventListener('abort', () => deadline.abort(outer.reason), { once: true });
            timer = setTimeout(() => { timedOut = true; deadline.abort(); }, timeoutMs);
            config.signal = deadline.signal;
        }

        try {
            const response = await fetch(url, config);

            if (!response.ok) {
                const error = await response.json().catch(() => ({ detail: response.statusText }));
                const err = new Error(ApiClient.formatErrorDetail(error && error.detail, response.status));
                err.status = response.status;
                err.detail = error && error.detail;
                throw err;
            }

            if (raw) return response;
            const text = await response.text();
            return text ? ApiClient.parseJson(text) : null;
        } catch (caught) {
            let error = caught;
            if (timedOut) {
                error = new Error(`no answer from the backend within ${Math.round(timeoutMs / 1000)} s`);
                error.name = 'TimeoutError';
            }
            // A request its caller cancelled (AbortSignal) is not a failure.
            if (!quiet && error && error.name !== 'AbortError') {
                const refused = Number.isInteger(error.status) && error.status >= 400 && error.status < 500;
                if (refused) console.warn(`API request refused (HTTP ${error.status}):`, error.message);
                else if (error.name === 'TimeoutError') console.warn(`API request ${endpoint}:`, error.message);
                else console.error('API request failed:', error);
            }
            throw error;
        } finally {
            if (timer) clearTimeout(timer);
        }
    }

    // Health
    /** Quiet: the header chip shows a failed health check (and its reason). */
    async health() {
        return this.request('/api/health', {}, { quiet: true });
    }

    // Authentication
    async login(email, password) {
        return this.request('/api/auth/login', {
            method: 'POST',
            body: { email, password },
        });
    }

    async logout() {
        return this.request('/api/auth/logout', { method: 'POST' });
    }

    async getUser() {
        // 401 here just means "logged out"; the caller handles it.
        return this.request('/api/auth/user', {}, { quiet: true });
    }

    // Strategies
    /** Validate a strategy *definition* by generating and checking its Starlark. */
    async validateDefinition(payload) {
        return this.request('/api/strategies/validate-definition', {
            method: 'POST',
            body: payload,
        });
    }

    /**
     * POST /api/strategies/import. ``extra`` carries the schema 2.0 file
     * fields the backend reads (``schema_version``, ``excluded``; the
     * excluded list is only counted, never imported).
     */
    async importStrategies(strategies, extra = {}) {
        return this.request('/api/strategies/import', {
            method: 'POST',
            body: { ...extra, strategies },
        });
    }

    /** POST /api/strategies: create one (409 when the ID exists, 422 list when invalid). */
    async createStrategy(config) {
        return this.request('/api/strategies', {
            method: 'POST',
            body: config,
        });
    }

    async listStrategies() {
        return this.request('/api/strategies');
    }

    async getStrategy(strategyUuid) {
        return this.request(`/api/strategies/${strategyUuid}`);
    }

    async updateStrategy(strategyUuid, config) {
        return this.request(`/api/strategies/${strategyUuid}`, {
            method: 'PUT',
            body: config,
        });
    }

    async deleteStrategy(strategyUuid) {
        return this.request(`/api/strategies/${strategyUuid}`, { method: 'DELETE' });
    }

    async deleteAllStrategies() {
        return this.request('/api/strategies/all', { method: 'DELETE' });
    }

    async getSignals() {
        return this.request('/api/signals');
    }

    // Parameters
    async getParamCatalog() {
        return this.request('/api/params/catalog');
    }

    // Sweeps
    async createSweep(sweepConfig) {
        return this.request('/api/sweeps', {
            method: 'POST',
            body: sweepConfig,
        });
    }

    /**
     * Whether the backend serves ``method path`` (from its OpenAPI schema).
     * Probing with the request itself would log a 404 / 405 in the browser
     * console on an older backend. Only a schema that was read is kept: when
     * it cannot be read (the backend restarting as the page opens, say) the
     * answer is null, "not known", and the next call asks again.
     */
    async hasEndpoint(path, method = 'get') {
        if (!this._openapi) {
            const asked = this.request('/openapi.json', {}, { quiet: true })
                .then(doc => (doc && typeof doc === 'object' && doc.paths && typeof doc.paths === 'object' ? doc.paths : null))
                .catch(() => null);
            this._openapi = asked;
            asked.then((paths) => { if (!paths && this._openapi === asked) this._openapi = null; });
        }
        const paths = await this._openapi;
        if (!paths) return null;
        return !!(paths[path] && paths[path][method.toLowerCase()]);
    }

    /**
     * The backend's plan of a sweep body without starting it (POST
     * /api/sweeps/plan: total, search_space, per-strategy cached / new,
     * cached_total / new_total, their min / max bounds, exact, warnings).
     * Quiet: the caller keeps its own estimate when it fails. ``signal``
     * cancels a preview the form no longer shows (the plan is heavy).
     */
    async planSweep(sweepConfig, { signal = null } = {}) {
        return this.request('/api/sweeps/plan', {
            method: 'POST',
            body: sweepConfig,
            signal,
        }, { quiet: true });
    }

    /** First page size of listSweeps() and the most it asks for (GET /api/sweeps ``limit``, le=10000). */
    static SWEEP_PAGE = 200;

    static SWEEP_LIMIT_MAX = 10000;

    /**
     * Sweep batches, newest first. With ``limit``: one request for that many.
     * Without: every batch. GET /api/sweeps has a limit but no offset, so the
     * limit grows (doubles) until an answer holds fewer batches than asked
     * for; the size that reached them all is where the next call starts. An
     * older backend that caps the limit at 200 (422 above) gives its newest
     * 200.
     */
    async listSweeps(limit = null) {
        if (limit !== null && limit !== undefined) return this.request(`/api/sweeps?limit=${limit}`);
        const page = ApiClient.SWEEP_PAGE;
        let max = this._sweepLimitMax || ApiClient.SWEEP_LIMIT_MAX;
        let size = Math.min(max, Math.max(page, this._sweepLimit || 0));
        for (;;) {
            let rows;
            try {
                rows = await this.request(`/api/sweeps?limit=${size}`, {}, { quiet: size > page });
            } catch (error) {
                if (error && error.status === 422 && size > page) {
                    max = page;
                    this._sweepLimitMax = page;
                    size = page;
                    continue;
                }
                throw error;
            }
            const count = Array.isArray(rows) ? rows.length : 0;
            if (count < size || size >= max) {
                this._sweepLimit = size;
                return rows;
            }
            size = Math.min(size * 2, max);
        }
    }

    async getSweep(batchId) {
        return this.request(`/api/sweeps/${batchId}`);
    }

    async controlSweep(batchId, action) {
        return this.request(`/api/sweeps/${batchId}/control`, {
            method: 'POST',
            body: { action },
        });
    }

    async deleteSweep(batchId) {
        return this.request(`/api/sweeps/${batchId}`, { method: 'DELETE' });
    }

    async getSweepProgress(batchId) {
        return this.request(`/api/sweeps/${batchId}/progress`, {}, { quiet: true });
    }

    /**
     * Pareto front of a batch. ``objectives`` is an optional list of
     * ``{metric, direction}``; the backend defaults to the batch's own.
     * ``timeoutMs``: see ``request``.
     */
    async getPareto(batchId, objectives = null, { timeoutMs = 0 } = {}) {
        const query = objectives && objectives.length
            ? `?objectives=${encodeURIComponent(objectives.map(o => `${o.metric}:${o.direction}`).join(','))}`
            : '';
        return this.request(`/api/sweeps/${batchId}/pareto${query}`, {}, { quiet: true, timeoutMs });
    }

    // Metrics catalog (key, label, unit, direction, objective)
    async getMetrics() {
        return this.request('/api/metrics', {}, { quiet: true });
    }

    /** Sweep form defaults: {default_concurrency, default_budget_pct, mode}. */
    async getSettingsDefaults() {
        return this.request('/api/settings/defaults', {}, { quiet: true });
    }

    // Runs
    /**
     * Query parameters that are null, undefined or '' are left out.
     * ``signal``: an AbortSignal that cancels the request (results no longer needed).
     * ``timeoutMs``: see ``request``.
     */
    async listRuns(params = {}, { signal = null, timeoutMs = 0 } = {}) {
        const clean = {};
        Object.keys(params || {}).forEach((key) => {
            const value = params[key];
            if (value === null || value === undefined || value === '') return;
            clean[key] = value;
        });
        const query = new URLSearchParams(clean).toString();
        return this.request(`/api/runs${query ? `?${query}` : ''}`, signal ? { signal } : {}, { timeoutMs });
    }

    async getRun(runId) {
        return this.request(`/api/runs/${runId}`);
    }

    /**
     * The newest backtest window seen in stored runs (GET
     * /api/runs/latest-window): {data_source, run_id, window_from, window_to,
     * window_label, window_sessions, slippage_setting, completed_runs,
     * runs_on_latest, runs_before_latest, runs_without_window}. Read from the
     * database only (the platform is not asked). ``dataSource`` 'live' /
     * 'mock'; null asks for the current client's source. Quiet: the callers
     * show nothing when it fails.
     */
    async getLatestWindow(dataSource = null) {
        const query = dataSource ? `?data_source=${encodeURIComponent(dataSource)}` : '';
        return this.request(`/api/runs/latest-window${query}`, {}, { quiet: true });
    }

    async deleteRun(runId) {
        return this.request(`/api/runs/${runId}`, { method: 'DELETE' });
    }

    async deleteRuns(batchId = null) {
        const query = batchId != null ? `?batch_id=${batchId}` : '';
        return this.request(`/api/runs${query}`, { method: 'DELETE' });
    }

    // Backtest data import / export (real backend round trip)
    /**
     * POST /api/runs/export. The backend streams
     * ``{format_version, exported_at, runs: [...], count}`` (``count`` last);
     * the body is collected into a Blob for download. ``total`` is the
     * X-Total-Count header (runs matched when the export started), or null.
     */
    async exportRuns({ format = 'json', runIds = null, batchId = null, includeRaw = true } = {}) {
        const body = { format, run_ids: runIds, batch_id: batchId };
        if (!includeRaw) body.include_raw = false;
        const response = await this.request('/api/runs/export', {
            method: 'POST',
            body,
        }, { raw: true });
        const disposition = response.headers.get('content-disposition') || '';
        const match = /filename="([^"]+)"/.exec(disposition);
        const filename = match ? match[1] : `runs_export_${Date.now()}.${format}`;
        const header = response.headers.get('x-total-count');
        const total = header !== null && header !== '' && Number.isFinite(Number(header)) ? Number(header) : null;
        return { blob: await response.blob(), filename, total };
    }

    /**
     * POST /api/runs/import -> {imported, skipped, errors}. Rows must say
     * data_source; ``defaultDataSource`` ('live' | 'mock') tags those that do not.
     */
    async importRuns(runs, { defaultDataSource = null, overwrite = false } = {}) {
        const body = { runs };
        if (defaultDataSource) body.default_data_source = defaultDataSource;
        if (overwrite) body.overwrite = true;
        return this.request('/api/runs/import', {
            method: 'POST',
            body,
        });
    }
}

/**
 * Push channel GET /ws: {type: 'hello'}, then {type: 'sweep_status', batch_id,
 * status} and {type: 'sweep_progress', batch_id, total, completed, skipped,
 * failed}. Listeners get every parsed message. It reconnects with a backoff;
 * polling stays the fallback, so a missing or broken socket only costs latency.
 */
class SweepEvents {
    constructor() {
        this.listeners = new Set();
        this.socket = null;
        this.connected = false;
        this._retry = 1000;
        this._timer = null;
        this._ping = null;
        this._stopped = false;
    }

    on(fn) {
        this.listeners.add(fn);
        return () => this.listeners.delete(fn);
    }

    emit(message) {
        this.listeners.forEach((fn) => {
            try {
                fn(message);
            } catch (error) {
                console.error('Sweep event listener failed:', error);
            }
        });
    }

    start() {
        if (this.socket || this._stopped || typeof WebSocket === 'undefined') return;
        let socket;
        try {
            const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
            // Same prefix as the REST base: behind /backtester/ the events
            // endpoint is /backtester/ws, not the site root's /ws.
            socket = new WebSocket(`${proto}//${window.location.host}${API_BASE}/ws`);
        } catch (error) {
            this._schedule();
            return;
        }
        this.socket = socket;
        socket.addEventListener('open', () => {
            this._retry = 1000;
            clearInterval(this._ping);
            this._ping = setInterval(() => {
                if (socket.readyState === WebSocket.OPEN) socket.send('ping');
            }, 25000);
        });
        socket.addEventListener('message', (event) => {
            let message;
            try {
                message = JSON.parse(event.data);
            } catch (error) {
                return;
            }
            if (!message || typeof message !== 'object') return;
            if (message.type === 'hello') {
                this.connected = true;
                this.emit({ type: 'connected' });
                return;
            }
            if (message.type === 'pong') return;
            this.emit(message);
        });
        socket.addEventListener('close', () => {
            const was = this.connected;
            this.connected = false;
            this.socket = null;
            clearInterval(this._ping);
            if (was) this.emit({ type: 'disconnected' });
            this._schedule();
        });
        // 'error' is always followed by 'close'; nothing to do here.
        socket.addEventListener('error', () => {});
    }

    _schedule() {
        if (this._stopped || this._timer) return;
        this._timer = setTimeout(() => {
            this._timer = null;
            this.start();
        }, this._retry);
        this._retry = Math.min(this._retry * 2, 30000);
    }

    stop() {
        this._stopped = true;
        clearTimeout(this._timer);
        clearInterval(this._ping);
        if (this.socket) this.socket.close();
    }
}

ApiClient.RAW_NUMBERS = '__rawNumbers';

const api = new ApiClient();
const sweepEvents = new SweepEvents();