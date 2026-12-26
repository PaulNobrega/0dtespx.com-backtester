/**
 * The Market data panel in the top bar: how far the bundled SPX / VIX data
 * runs (GET /api/market-data), the last refresh in plain words and the
 * Refresh button (POST /api/market-data/refresh, always 202 with the status;
 * ``started`` false when a refresh was already running).
 *
 * The status is read when the page loads, when the panel opens and when the
 * page becomes visible again. It is polled only while a refresh runs
 * (``refresh.state`` "running"); polling stops as soon as it is idle.
 * Outcomes are announced through #marketDataAnnounce, a live region outside
 * the panel, so they are heard with the panel closed too.
 */
const marketDataUI = {
    /** Polling interval while a refresh runs. */
    POLL_MS: 1500,
    /** Longest wait between retries while the backend does not answer during a refresh. */
    MAX_RETRY_MS: 30000,
    WEEKDAYS: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],

    status: null,      // the last GET /api/market-data (or POST) body
    loadError: null,   // why the last read failed, in words (null: it worked)
    notice: null,      // the answer to the last Refresh click, when it needs words of its own
    posting: false,    // a POST /api/market-data/refresh is on its way
    seq: 0,            // only the newest answer is shown (reads can overlap)
    timer: null,
    retryMs: 0,
    els: null,

    init() {
        const btn = document.getElementById('marketDataBtn');
        const panel = document.getElementById('marketDataPanel');
        if (!btn || !panel || this.els) return;
        panel.innerHTML = `
            <div class="md-panel-head">
                <h2 class="md-title" id="marketDataTitle">Market data</h2>
                <button class="md-close" id="marketDataClose" type="button" aria-label="Close the market data panel"
                        title="Close">&times;</button>
            </div>
            <p class="md-coverage" id="marketDataCoverage"></p>
            <p class="md-detail" id="marketDataDetail" hidden></p>
            <p class="md-detail" id="marketDataSource" hidden></p>
            <div class="md-outcome" id="marketDataOutcome">
                <p class="md-outcome-title"><span id="marketDataOutcomeTitle"></span>
                    <span class="md-when" id="marketDataOutcomeWhen"></span></p>
                <p class="md-outcome-text" id="marketDataOutcomeText" hidden></p>
                <p class="md-outcome-extra" id="marketDataOutcomeExtra" hidden></p>
                <div class="md-warnings" id="marketDataWarnings" hidden>
                    <p class="md-warnings-title">Warnings</p>
                    <ul id="marketDataWarningList"></ul>
                </div>
            </div>
            <p class="md-notice" id="marketDataNotice" hidden></p>
            <div class="md-actions">
                <button class="btn btn-sm btn-primary md-refresh" id="marketDataRefresh" type="button"
                        aria-describedby="marketDataHint" aria-disabled="false">
                    <span class="md-spinner" aria-hidden="true"></span><span id="marketDataRefreshLabel">Refresh</span>
                </button>
                <span class="md-hint" id="marketDataHint"></span>
            </div>
            <p class="md-note" id="marketDataNote" hidden></p>`;
        const $ = (id) => document.getElementById(id);
        this.els = {
            btn, panel,
            chipState: $('marketDataChipState'),
            coverage: $('marketDataCoverage'),
            detail: $('marketDataDetail'),
            source: $('marketDataSource'),
            outcome: $('marketDataOutcome'),
            outcomeTitle: $('marketDataOutcomeTitle'),
            outcomeWhen: $('marketDataOutcomeWhen'),
            outcomeText: $('marketDataOutcomeText'),
            outcomeExtra: $('marketDataOutcomeExtra'),
            warnings: $('marketDataWarnings'),
            warningList: $('marketDataWarningList'),
            notice: $('marketDataNotice'),
            refresh: $('marketDataRefresh'),
            refreshLabel: $('marketDataRefreshLabel'),
            hint: $('marketDataHint'),
            note: $('marketDataNote'),
            announce: $('marketDataAnnounce'),
        };
        btn.addEventListener('click', () => (panel.hidden ? this.open() : this.close()));
        $('marketDataClose').addEventListener('click', () => this.close({ focus: true }));
        this.els.refresh.addEventListener('click', () => this.refresh());
        const onEscape = (e) => {
            if (e.key === 'Escape' && !panel.hidden) {
                e.stopPropagation();
                this.close({ focus: true });
            }
        };
        btn.addEventListener('keydown', onEscape);
        panel.addEventListener('keydown', onEscape);
        // Any click outside the panel (and its button) closes it; the click still reaches its target.
        this._outside = (e) => {
            if (!panel.contains(e.target) && !btn.contains(e.target)) this.close();
        };
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && !this.timer) this.load();
        });
        this.render();
        this.load();
    },

    // ----- panel -----

    open() {
        const { btn, panel } = this.els;
        panel.hidden = false;
        btn.setAttribute('aria-expanded', 'true');
        document.addEventListener('click', this._outside, true);
        if (!this.timer) this.load();  // fresh on every look (a refresh started elsewhere shows at once)
    },

    close({ focus = false } = {}) {
        const { btn, panel } = this.els;
        panel.hidden = true;
        btn.setAttribute('aria-expanded', 'false');
        document.removeEventListener('click', this._outside, true);
        if (focus) btn.focus();
    },

    isOpen() {
        return !!this.els && !this.els.panel.hidden;
    },

    // ----- backend -----

    async load() {
        const seq = ++this.seq;
        clearTimeout(this.timer);
        this.timer = null;
        try {
            const status = await api.request('/api/market-data', {}, { quiet: true });
            if (seq !== this.seq) return;
            this.loadError = null;
            this.retryMs = 0;
            this.apply(status);
        } catch (error) {
            if (seq !== this.seq) return;
            this.loadError = `The market data status could not be read: ${this.reason(error)}.`;
            if (this.isRunning()) {
                // A refresh was running: keep showing it and ask again, less and less often.
                this.retryMs = Math.min(this.MAX_RETRY_MS, Math.max(this.POLL_MS * 2, this.retryMs * 2));
                this.timer = setTimeout(() => this.load(), this.retryMs);
            }
            this.render();
        }
    },

    async refresh() {
        if (this.posting || this.isRunning()) return;  // busy: the button is aria-disabled and ignores clicks
        this.posting = true;
        this.notice = null;
        const seq = ++this.seq;  // an older read in flight is not shown over this answer
        clearTimeout(this.timer);
        this.timer = null;
        this.render();
        let status;
        try {
            status = await api.request('/api/market-data/refresh', { method: 'POST' }, { quiet: true });
        } catch (error) {
            this.posting = false;
            this.notice = `The refresh could not be started: ${this.reason(error)}. Try again in a moment.`;
            this.announce(this.notice);
            this.render();
            return;
        }
        this.posting = false;
        if (seq === this.seq) this.loadError = null;
        const already = status && status.started === false;
        if (already) {
            const r = status.refresh || {};
            const since = r.started_at ? ` (started ${fmt.time(r.started_at)})` : '';
            this.notice = `A refresh was already running${since}; its progress is shown here.`;
        }
        this.announce(already ? 'A market data refresh is already running.' : 'Market data refresh started.');
        // The POST answer says "running": the first poll then sees the outcome (and announces it).
        this.apply(status, { forceRunning: true });
    },

    /** Show a status body; announce an outcome the page saw coming; poll while it runs. */
    apply(status, { forceRunning = false } = {}) {
        if (!status || typeof status !== 'object') return;
        const before = this.refreshState();
        this.status = status;
        const after = this.refreshState() || { state: 'idle' };
        const wasRunning = forceRunning || (before && before.state === 'running');
        if (wasRunning && after.state !== 'running') {
            this.notice = null;
            this.announce(`Market data: ${this.outcomeTitle(after)}. ${after.message || ''}`.trim());
            // Saved strategies may have new code (and sweep plans new cache counts).
            if ((after.appended_days || []).length || after.strategies_updated) {
                if (typeof strategyUI !== 'undefined' && typeof strategyUI.loadStrategies === 'function') {
                    strategyUI.loadStrategies();
                }
            }
        } else if (after.state === 'running' && after.waiting_for_sweep
                   && !(before && before.state === 'running' && before.waiting_for_sweep)) {
            this.announce(`Market data: ${after.stage_text || 'waiting for the active sweeps to finish.'}`);
        }
        this.render();
        clearTimeout(this.timer);
        this.timer = after.state === 'running' ? setTimeout(() => this.load(), this.POLL_MS) : null;
    },

    // ----- words -----

    refreshState() {
        return (this.status && this.status.refresh) || null;
    },

    isRunning() {
        const r = this.refreshState();
        return !!r && r.state === 'running';
    },

    /** Why a request failed, without internals. */
    reason(error) {
        if (error && Number.isInteger(error.status)) return `the backend answered with an error (HTTP ${error.status})`;
        return 'the backend did not answer';
    },

    /** "2026-12-21" -> "Mon 2026-12-21" (the date is a market day, not a moment: no time zone). */
    dayText(iso) {
        if (!iso) return '';
        const d = new Date(`${iso}T12:00:00Z`);
        return Number.isNaN(d.getTime()) ? String(iso) : `${this.WEEKDAYS[d.getUTCDay()]} ${iso}`;
    },

    plural(n, one, many = `${one}s`) {
        return `${n} ${n === 1 ? one : many}`;
    },

    coverageText() {
        const s = this.status;
        if (!s) return this.loadError || 'Reading the market data status\u2026';
        if (s.data_problem) return s.data_problem;
        if (!s.coverage) return 'The market data could not be read.';
        const through = `SPX / VIX data through ${this.dayText(s.coverage.last_close)}`;
        const n = s.days_behind;
        if (n === 0) return `${through}, up to date.`;
        if (Number.isInteger(n) && n > 0) return `${through}, ${this.plural(n, 'market day')} behind.`;
        return `${through}.`;
    },

    detailText() {
        const s = this.status;
        if (!s || !s.coverage) return '';
        const c = s.coverage;
        const parts = [`Its filters (daily SMA and RSI, IV rank, EMA crossover) work for sessions ${c.first_session} `
            + `to ${c.last_session} (${fmt.count(c.sessions)} market days; a session uses the closes before it).`];
        if (s.latest_completed_day) {
            parts.push(`The latest completed market day is ${this.dayText(s.latest_completed_day)} `
                + '(a day counts from 18:00 New York time).');
        }
        if (s.calendar_note) parts.push(s.calendar_note);
        return parts.join(' ');
    },

    sourceText() {
        const s = this.status;
        if (!s || !s.coverage) return '';
        const from = s.source === 'runtime' ? 'Source: data this app refreshed.'
            : 'Source: the data files that come with the app.';
        return s.source_note ? `${from} ${s.source_note}` : from;
    },

    outcomeTitle(r) {
        if (!r) return 'No refresh yet';
        switch (r.state) {
            case 'running': return 'Refreshing\u2026';
            case 'succeeded': return (r.appended_days || []).length ? 'Last refresh: updated' : 'Last refresh: nothing new to add';
            case 'partial': return (r.appended_days || []).length ? 'Last refresh: partly updated'
                : 'Last refresh: nothing added yet';
            case 'failed': return 'Last refresh failed';
            default: return 'No refresh yet';
        }
    },

    outcomeWhen(r) {
        if (!r || r.state === 'idle') return '';
        const auto = r.trigger === 'startup' ? ', automatic at startup' : '';
        if (r.state === 'running') return r.started_at ? `started ${fmt.time(r.started_at)}${auto}` : auto.slice(2);
        return r.finished_at ? `${fmt.time(r.finished_at)}${auto}` : auto.slice(2);
    },

    outcomeExtra(r) {
        const s = this.status || {};
        if (!r) return '';
        if (r.state === 'running') {
            // The stage text names the sweeps; a paused one can hold the update for a long time.
            return r.waiting_for_sweep
                ? 'A paused sweep holds the update until it is resumed and finishes, or is cancelled.' : '';
        }
        const parts = [];
        const n = Number(r.strategies_updated) || 0;
        if (n > 0) {
            parts.push(`${this.plural(n, 'saved strategy', 'saved strategies')} ${n === 1 ? 'was' : 'were'} `
                + 'updated to embed the new data.');
        }
        if ((r.appended_days || []).length) {
            // A run's identity includes its code, and the code embeds the data range.
            parts.push('Strategies that use this data embed the new days from now on, so their runs and sweeps '
                + 'start afresh instead of reusing earlier results.');
        }
        if (r.state === 'failed' && s.last_success_at) {
            parts.push(`Last successful refresh: ${fmt.time(s.last_success_at)}.`);
        }
        return parts.join(' ');
    },

    chipState() {
        const s = this.status;
        if (!s) {
            return this.loadError ? { cls: 'md-unknown', text: 'unavailable' } : { cls: 'md-loading', text: 'checking' };
        }
        const r = this.refreshState() || {};
        if (r.state === 'running') {
            return r.waiting_for_sweep ? { cls: 'md-running', text: 'waiting for sweep' }
                : { cls: 'md-running', text: 'refreshing\u2026' };
        }
        if (s.data_problem || !s.coverage) return { cls: 'md-problem', text: 'unreadable' };
        const n = s.days_behind;
        if (r.state === 'failed' && n !== 0) return { cls: 'md-failed', text: 'refresh failed' };
        if (n === 0) return { cls: 'md-ok', text: 'up to date' };
        if (Number.isInteger(n) && n > 0) return { cls: 'md-behind', text: `${this.plural(n, 'day')} behind` };
        return { cls: 'md-unknown', text: `through ${s.coverage.last_close}` };
    },

    hintText() {
        const mock = !!(this.status && this.status.mock);
        const sources = 'Cboe, FRED, Yahoo, CNBC, Dukascopy';
        return `Downloads ${mock ? 'real ' : ''}SPX / VIX data from public sources (${sources})`
            + `${mock ? ', also in mock mode' : ''}. It never contacts the backtesting platform.`;
    },

    noteText() {
        const s = this.status;
        if (!s) return '';
        if (s.auto_refresh_note) return s.auto_refresh_note;
        if (s.auto_refresh && !s.mock) {
            return 'At startup the app refreshes by itself when the data is more than 1 market day behind.';
        }
        return '';
    },

    // ----- render -----

    /** Plain text into ``el`` (hidden when empty); a date ("Mon 2026-12-21") never breaks at a line end. */
    setText(el, text) {
        el.innerHTML = fmt.escape(text || '').replace(/(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) )?\d{4}-\d{2}-\d{2}/g,
            (m) => `<span class="md-nowrap">${m}</span>`);
        el.hidden = !text;
    },

    render() {
        if (!this.els) return;
        const e = this.els;
        const r = this.refreshState();
        const chip = this.chipState();
        e.btn.className = `md-chip ${chip.cls}`;
        e.chipState.textContent = chip.text;
        const coverage = this.coverageText();
        const outcome = this.status ? this.outcomeTitle(r) : '';
        e.btn.title = `${coverage} ${outcome}${outcome && !outcome.endsWith('\u2026') ? '.' : ''}`.trim();

        this.setText(e.coverage, coverage);
        e.coverage.classList.toggle('md-coverage-problem', !!(this.status ? (this.status.data_problem || !this.status.coverage)
            : this.loadError));
        this.setText(e.detail, this.detailText());
        this.setText(e.source, this.sourceText());

        e.outcome.hidden = !this.status;
        e.outcome.className = `md-outcome md-outcome-${(r && r.state) || 'idle'}`;
        e.outcomeTitle.textContent = this.outcomeTitle(r);
        e.outcomeWhen.textContent = this.outcomeWhen(r);
        this.setText(e.outcomeText, r ? (r.state === 'running' ? (r.stage_text || r.message) : r.message) : '');
        this.setText(e.outcomeExtra, this.outcomeExtra(r));
        const warnings = (r && r.state !== 'running' && Array.isArray(r.warnings)) ? r.warnings : [];
        e.warningList.replaceChildren(...warnings.map((w) => {
            const li = document.createElement('li');
            this.setText(li, w);
            return li;
        }));
        e.warnings.hidden = !warnings.length;

        // A failed read while the status is known shows under it (the last known state stays).
        this.setText(e.notice, this.notice || (this.status ? this.loadError : null));

        const busy = this.posting || this.isRunning();
        e.refresh.setAttribute('aria-disabled', busy ? 'true' : 'false');
        e.refresh.classList.toggle('is-busy', busy);
        e.refreshLabel.textContent = busy ? 'Refreshing\u2026' : 'Refresh';
        e.hint.textContent = this.hintText();
        this.setText(e.note, this.noteText());
    },

    /** Say ``text`` through the live region (cleared first, so a repeated text is heard again). */
    announce(text) {
        const el = this.els && this.els.announce;
        if (!el || !text) return;
        el.textContent = '';
        setTimeout(() => { el.textContent = text; }, 60);
    },
};

document.addEventListener('DOMContentLoaded', () => marketDataUI.init());
