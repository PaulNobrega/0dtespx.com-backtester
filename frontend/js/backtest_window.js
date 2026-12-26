/**
 * Backtest windows: the platform sessions a backtest covered.
 *
 * Every completed run stores the window the platform reported with its
 * result (GET /api/runs rows and GET /api/runs/{id}): ``window_from`` /
 * ``window_to`` (YYYY-MM-DD), ``window_sessions`` (the platform's
 * total_sessions), ``window_label`` ("all trading sessions") and
 * ``slippage_setting`` ("0.05"). Failed runs, and runs stored before windows
 * were kept, have nulls.
 *
 * Every backtest runs over the platform's full history, which grows by one
 * session each trading day. The sweep cache does not look at the window, so
 * a run cached on an earlier day covers fewer sessions than a new backtest
 * would. ``windowFmt`` words windows; ``latestWindows`` holds the newest
 * window seen per data source (GET /api/runs/latest-window, read from the
 * database: the platform itself is not asked).
 */

const windowFmt = {
    MONTHS: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],

    /** 'YYYY-MM-DD' (a longer ISO timestamp is cut to its date) -> {y, m, d}, else null. */
    parse(value) {
        const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value ?? '').trim());
        if (!m) return null;
        const y = Number(m[1]);
        const mo = Number(m[2]);
        const d = Number(m[3]);
        return mo >= 1 && mo <= 12 && d >= 1 && d <= 31 ? { y, m: mo, d } : null;
    },

    /**
     * "Dec 22, 2026" for '2026-12-22', as written (no time zone shift);
     * ``{year: false}`` leaves the year out ("Dec 22"). Text that is not a
     * date is shown as given; nothing is the em dash.
     */
    date(value, { year = true } = {}) {
        if (value === null || value === undefined || value === '') return fmt.DASH;
        const p = windowFmt.parse(value);
        if (!p) return String(value);
        return `${windowFmt.MONTHS[p.m - 1]} ${p.d}${year ? `, ${p.y}` : ''}`;
    },

    /** "Jun 16, 2022 \u2013 Dec 22, 2026"; an unknown end is the em dash. */
    range(from, to) {
        return `${windowFmt.date(from)} \u2013 ${windowFmt.date(to)}`;
    },

    /** "1,049 sessions" (the platform's session count of the window), or '' when unknown. */
    sessions(value) {
        const n = fmt.num(value);
        return n === null ? '' : fmt.plural(n, 'session');
    },

    /** The platform's slippage setting in dollars ("0.05" -> "$0.05"); other text as given. */
    slippage(value) {
        if (value === null || value === undefined || String(value).trim() === '') return fmt.DASH;
        const text = String(value).trim();
        const n = Number(text);
        if (!Number.isFinite(n)) return text;
        const places = Math.max(2, (text.split('.')[1] || '').length);
        return `${n < 0 ? '-' : ''}$${Math.abs(n).toFixed(Math.min(places, 6))}`;
    },

    /** Does ``w`` (a run, a sweep window or a latest-window answer) have a recorded window? */
    known(w) {
        return !!(w && windowFmt.parse(w.window_to));
    },

    /** Identity of a window: two runs with the same key covered the same sessions. */
    key(w) {
        return w ? `${w.window_from || ''}|${w.window_to || ''}|${w.window_sessions ?? ''}` : '';
    },

    /** "Jun 16, 2022 \u2013 Dec 22, 2026 \u00b7 1,049 sessions" (the session count when known). */
    text(w) {
        if (!windowFmt.known(w)) return fmt.DASH;
        const sessions = windowFmt.sessions(w.window_sessions);
        return `${windowFmt.range(w.window_from, w.window_to)}${sessions ? ` \u00b7 ${sessions}` : ''}`;
    },

    /** The newer of two windows (later end, then more sessions); either may be null. */
    newer(a, b) {
        if (!windowFmt.known(a)) return windowFmt.known(b) ? b : null;
        if (!windowFmt.known(b)) return a;
        if (a.window_to !== b.window_to) return a.window_to > b.window_to ? a : b;
        return (fmt.num(b.window_sessions) || 0) > (fmt.num(a.window_sessions) || 0) ? b : a;
    },
};

/**
 * The newest backtest window seen, per data source ('live' / 'mock'; ''
 * is the client's own source, also stored under the source it answered
 * for). Listeners are called after every answer that changed something.
 */
class LatestWindows {
    constructor() {
        this.bySource = new Map();
        this._seq = new Map();
        this._loading = new Map();
        this._listeners = [];
    }

    /**
     * The newest window of ``source`` (null: the client's own), from
     * GET /api/runs/latest-window. A known answer is reused unless ``force``
     * (runs were stored, deleted or imported since); a forced load always
     * asks again and only the newest answer is kept. Resolves to the answer,
     * or null when it is unknown (an older backend, a failed request).
     */
    load(source = null, { force = false } = {}) {
        const key = source || '';
        if (!force && this.bySource.has(key)) return Promise.resolve(this.bySource.get(key));
        if (!force && this._loading.has(key)) return this._loading.get(key);
        if (typeof api === 'undefined' || typeof api.getLatestWindow !== 'function') return Promise.resolve(null);
        const seq = (this._seq.get(key) || 0) + 1;
        this._seq.set(key, seq);
        const asked = api.getLatestWindow(source || null)
            .then((res) => {
                if (this._seq.get(key) !== seq) return this.bySource.get(key) || null;
                const value = res && typeof res === 'object' ? res : null;
                this.store(key, value);
                if (value && (value.data_source === 'live' || value.data_source === 'mock') && value.data_source !== key) {
                    this.store(value.data_source, value);
                }
                return value;
            })
            .catch(() => this.bySource.get(key) || null)
            .finally(() => { if (this._loading.get(key) === asked) this._loading.delete(key); });
        this._loading.set(key, asked);
        return asked;
    }

    store(key, value) {
        const before = JSON.stringify(this.bySource.get(key) ?? null);
        this.bySource.set(key, value);
        if (JSON.stringify(value ?? null) !== before) this._listeners.forEach((fn) => {
            try {
                fn(key, value);
            } catch (error) {
                console.error('Backtest window listener failed:', error);
            }
        });
    }

    /** The last answer for ``source`` (null: the client's own), or null. */
    get(source = null) {
        return this.bySource.get(source || '') || null;
    }

    /** Ask again for every source asked before (stored runs changed). */
    refresh() {
        const keys = this.bySource.size ? [...this.bySource.keys()] : [''];
        return Promise.all(keys.map(k => this.load(k || null, { force: true })));
    }

    on(fn) {
        this._listeners.push(fn);
    }
}

const latestWindows = new LatestWindows();
