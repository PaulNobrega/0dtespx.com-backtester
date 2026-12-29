/**
 * Results: filterable / sortable / paginated runs table, the scatter
 * correlator with its Pareto front, the run detail and the multi-run
 * comparison.
 *
 * Values follow CONTRACT.md: null is "unavailable" (an em dash, never 0, never
 * plotted), 0 is a real value, drawdowns are magnitudes shown as losses.
 * Everything that comes from a run (ids, params, messages, code) is inserted
 * as text, never as HTML.
 */

class ResultsUI {
    constructor() {
        this.runs = [];            // current table page
        this.total = 0;            // rows matching the filters (server total)
        this.plotRuns = [];        // runs behind the correlator (all matching, up to PLOT_CAP)
        this.plotTotal = 0;
        this.filters = { batch_id: '', strategy_id: '', status: '', entry_mode: '' };
        this.sort = { field: 'id', order: 'desc' };
        this.page = 0;
        this.pageSize = 100;
        this.selected = new Set(); // run ids for the comparison overlay
        this.sweeps = [];
        this.serverPareto = null;  // {batchId, ids:Set, objectives, size}
        this._seq = 0;
        this._reloadTimer = null;
        this._lastAutoReload = 0;
        this._plotKey = null;      // filters the correlator dataset was loaded for
        this._plotLoadedAt = 0;    // Date.now() when it was loaded
        this._plotDirty = true;    // a dataset reload is owed (requested, not yet applied)
        this._plotBehind = false;  // the table is newer than the chart (automatic reload)
        this._reloadPlot = false;  // the pending automatic reload must refetch the dataset
        this._plotTimer = null;
        this._busySeq = 0;         // the newest load while it is in flight (0: none)
        this._autoOwed = false;    // an automatic reload came during a load: it runs once that load settles
        this._plotFetch = null;    // the correlator dataset request in flight: {key, promise, controller}
        this._plotUndrawn = false; // a dataset was applied but the chart is not drawn from it yet
        this._retryTimer = null;   // automatic retry after a transient load failure
        this._retryAt = 0;         // when that retry runs (Date.now() ms; 0: none)
        this._retries = 0;
        this._timeouts = 0;        // consecutive load timeouts: each doubles the next deadline (loadTimeout)
        this._plotWaitSince = 0;   // since when the chart area waits for a dataset (0: not waiting)
        this._plotLoadFailed = false; // the failed load included the chart dataset (its note says so)
        this._noteFailed = false;  // the correlator note reports a failed refresh right now
        this._dirChosen = { x: false, y: false };
        this._plotRunIds = [];
        // Strategy ids of every dataset loaded so far: the Strategy filter keeps
        // offering them while another strategy is selected (imported runs whose
        // strategy is not in the library included).
        this._strategyIds = new Set();
        this.state = 'loading';
    }

    static PLOT_CAP = 5000;
    static PLOT_PAGE = 500;
    /** While sweeps run, automatic reloads refetch the correlator dataset at most this often. */
    static PLOT_REFRESH_MS = 30000;
    /**
     * Deadline of each runs request (table page, dataset pages, the sweep's
     * Pareto front). Automatic reloads wait for the load in flight, so one
     * request that never answers (a stalled connection, a stuck backend
     * request) would otherwise hold the chart and the table on "Loading"
     * for good. A timeout goes the way of any transient failure: message,
     * automatic retry with backoff; consecutive timeouts double the deadline
     * (loadTimeout), so a backend slower than it still gets the chart drawn.
     */
    static LOAD_TIMEOUT_MS = 45000;
    /** After this many seconds the chart's Loading line also says how long it has waited. */
    static SLOW_LOAD_S = 10;
    static MAX_COMPARE = 8;

    static COLUMNS = [
        { key: 'select', label: '', sortable: false },
        { key: 'id', label: 'ID', sortable: true },
        { key: 'batch_id', label: 'Sweep', sortable: true },
        { key: 'strategy_id', label: 'Strategy', sortable: true },
        { key: 'data_source', label: 'Source', sortable: false },
        { key: 'status', label: 'Status', sortable: true },
        { key: 'total_pnl', label: 'Total P&L', sortable: true, metric: true },
        { key: 'cagr_pct', label: 'CAGR', sortable: true, metric: true },
        { key: 'win_rate', label: 'Win rate', sortable: true, metric: true },
        { key: 'sharpe_ratio', label: 'Sharpe', sortable: true, metric: true },
        { key: 'mar_ratio', label: 'MAR', sortable: true, metric: true },
        { key: 'max_drawdown_pct', label: 'Max DD', sortable: true, metric: true },
        { key: 'trade_count', label: 'Trades', sortable: true, metric: true },
        { key: 'actions', label: 'Actions', sortable: false },
    ];

    async init() {
        const on = (id, ev, fn) => {
            const el = document.getElementById(id);
            if (el) el.addEventListener(ev, fn);
        };
        on('refreshRunsBtn', 'click', () => this.loadRuns());
        on('exportRunsBtn', 'click', () => this.exportRuns());
        on('importRunsBtn', 'click', () => this.importRuns());
        on('deleteAllRunsBtn', 'click', () => this.deleteAllRuns());

        on('runsBatchFilter', 'change', (e) => this.setFilters({ batch_id: e.target.value }));
        on('runsStrategyFilter', 'change', (e) => this.setFilters({ strategy_id: e.target.value }));
        on('runsStatusFilter', 'change', (e) => this.setFilters({ status: e.target.value }));
        on('runsEntryModeFilter', 'change', (e) => this.setFilters({ entry_mode: e.target.value }));
        // Paging and sorting change only the table page, not the correlator dataset.
        on('runsPageSize', 'change', (e) => {
            this.pageSize = Number(e.target.value) || 100;
            this.page = 0;
            this.loadRuns({ plot: false });
        });
        on('runsPrevPage', 'click', () => { if (this.page > 0) { this.page -= 1; this.loadRuns({ plot: false }); } });
        on('runsNextPage', 'click', () => {
            if ((this.page + 1) * this.pageSize < this.total) { this.page += 1; this.loadRuns({ plot: false }); }
        });

        on('xParam', 'change', () => { this._dirChosen.x = false; this.updateCorrelator(); });
        on('yParam', 'change', () => { this._dirChosen.y = false; this.updateCorrelator(); });
        on('colorMetric', 'change', () => this.updateCorrelator());
        on('paretoToggle', 'change', () => this.updateCorrelator());
        on('paretoDirX', 'change', () => { this._dirChosen.x = true; this.updateCorrelator(); });
        on('paretoDirY', 'change', () => { this._dirChosen.y = true; this.updateCorrelator(); });

        on('compareRunsBtn', 'click', () => this.compareSelected());
        on('clearRunSelectionBtn', 'click', () => { this.selected.clear(); this.renderRuns(); this.updateCompareBar(); });
        on('correlatorZoomReset', 'click', () => this.resetZoom());
        const plotEl = document.getElementById('correlatorPlot');
        if (plotEl) {
            // The Retry button of a failed first load lives in the chart area.
            plotEl.addEventListener('click', (e) => {
                if (e.target.closest('button[data-action=retry-runs]')) this.loadRuns();
            });
            ResultsUI.watchSize(plotEl);
        }

        const head = document.getElementById('runsTableHead');
        if (head) {
            head.addEventListener('click', (e) => {
                const btn = e.target.closest('button[data-sort]');
                if (btn) this.toggleSort(btn.dataset.sort);
            });
        }
        const body = document.getElementById('runsTableBody');
        if (body) {
            body.addEventListener('click', (e) => {
                const btn = e.target.closest('button[data-action]');
                if (!btn) return;
                const id = Number(btn.dataset.id);
                if (!Number.isInteger(id)) return;
                if (btn.dataset.action === 'view') this.viewRun(id);
                else if (btn.dataset.action === 'why') this.showError(id);
                else if (btn.dataset.action === 'delete') this.deleteRun(id);
            });
            body.addEventListener('change', (e) => {
                const box = e.target.closest('input[data-select]');
                if (box) this.toggleSelected(Number(box.dataset.select), box.checked);
            });
        }

        // A newer window seen (another source in view, or a refresh): the
        // summary and the row marks follow without reloading the runs.
        if (typeof latestWindows !== 'undefined') {
            latestWindows.on(() => {
                if (this.state !== 'ready') return;
                const before = this._windowSignature;
                this.computeWindowView();
                this.renderWindowSummary();
                if (this._windowSignature !== before) this.renderRuns();
            });
        }

        // Cross-view events from the queue (no globals).
        document.addEventListener('runs:changed', (e) => this.onRunsChanged(e.detail || {}));
        document.addEventListener('sweeps:loaded', (e) => this.onSweepsLoaded((e.detail && e.detail.sweeps) || []));
        document.addEventListener('results:show', (e) => this.show(e.detail || {}));
        document.addEventListener('results:open-run', (e) => {
            const id = e.detail && Number(e.detail.runId);
            if (Number.isInteger(id)) this.viewRun(id);
        });

        this.renderHead();
        // The chart area is never a bare line: Loading (or Plotly missing) from the start.
        this.renderPlotLoading(JSON.stringify(this.queryFilters()));
        await metricCatalog.load();
        this.populateCorrelatorParams();
        if (typeof queueUI !== 'undefined' && Array.isArray(queueUI.sweeps)) this.onSweepsLoaded(queueUI.sweeps);
        await this.loadRuns();
    }

    escape(value) {
        return fmt.escape(value);
    }

    /**
     * Text for Plotly labels. Plotly renders its own small HTML subset and
     * decodes only some named entities (not &quot;), so escape just & < >.
     */
    static plotText(value) {
        return String(value === null || value === undefined ? '' : value)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    // ------------------------------------------------------------------
    // Loading
    // ------------------------------------------------------------------

    queryFilters() {
        const out = {};
        if (this.filters.batch_id !== '') out.batch_id = this.filters.batch_id;
        if (this.filters.strategy_id !== '') out.strategy_id = this.filters.strategy_id;
        if (this.filters.status !== '') out.status = this.filters.status;
        if (this.filters.entry_mode !== '') out.entry_mode = this.filters.entry_mode;
        return out;
    }

    setFilters(patch) {
        Object.assign(this.filters, patch);
        this.page = 0;
        this.syncFilterControls();
        this.loadRuns();
    }

    syncFilterControls() {
        const set = (id, value) => {
            const el = document.getElementById(id);
            if (!el) return;
            if (value !== '' && ![...el.options].some(o => o.value === String(value))) {
                const opt = document.createElement('option');
                opt.value = String(value);
                opt.textContent = id === 'runsBatchFilter' ? `#${value}` : String(value);
                el.appendChild(opt);
            }
            el.value = String(value);
        };
        set('runsBatchFilter', this.filters.batch_id);
        set('runsStrategyFilter', this.filters.strategy_id);
        set('runsStatusFilter', this.filters.status);
        set('runsEntryModeFilter', this.filters.entry_mode);
    }

    /**
     * All runs matching the filters (paged requests), for the correlator.
     * ``signal`` (an AbortSignal) stops it between pages and cancels the
     * request in flight once nobody waits for this dataset any more.
     */
    async fetchAllRuns(filters, signal = null) {
        const runs = [];
        let total = 0;
        let offset = 0;
        for (;;) {
            const res = await api.listRuns({ ...filters, sort: 'id', order: 'desc', limit: ResultsUI.PLOT_PAGE, offset },
                { signal, timeoutMs: this.loadTimeout() });
            const page = (res && Array.isArray(res.runs)) ? res.runs : [];
            total = res && Number.isFinite(Number(res.total)) ? Number(res.total) : runs.length + page.length;
            runs.push(...page);
            offset += page.length;
            if (!page.length || runs.length >= total || runs.length >= ResultsUI.PLOT_CAP) break;
            if (signal && signal.aborted) break;
        }
        return { runs: runs.slice(0, ResultsUI.PLOT_CAP), total };
    }

    /**
     * The correlator dataset for ``plotKey``. A load that supersedes another
     * one for the same filters (sorting or paging the table while the chart
     * data loads) shares its request instead of starting it again, so on a
     * slow backend the chart still arrives. ``fresh`` (a reload asked for new
     * data) starts a new request. A request nobody waits for is cancelled.
     */
    plotDataset(filters, plotKey, fresh) {
        const current = this._plotFetch;
        if (current && current.key === plotKey && !fresh) return current.promise;
        if (current) current.controller.abort();
        const controller = new AbortController();
        const entry = { key: plotKey, controller, promise: this.fetchAllRuns(filters, controller.signal) };
        this._plotFetch = entry;
        const done = () => { if (this._plotFetch === entry) this._plotFetch = null; };
        entry.promise.then(done, done);
        return entry.promise;
    }

    /**
     * Reload the table page and, with `plot` (the default), the correlator
     * dataset: every matching run, paged up to PLOT_CAP. `{plot: false}`
     * reloads only the table; the dataset is still refetched when the filters
     * changed or an earlier dataset reload was superseded before it applied.
     *
     * The newest load wins. A user's change (filters, sorting, paging,
     * Refresh) supersedes a load in flight; an automatic reload never does
     * (scheduleReload waits until the load in flight settles), so a slow
     * backend cannot keep the chart from being drawn while sweeps run.
     */
    async loadRuns(options = {}) {
        const seq = ++this._seq;
        this._busySeq = seq;
        this.clearRetry();
        try {
            await this._loadRuns(seq, options);
        } finally {
            if (this._busySeq === seq) {
                this._busySeq = 0;
                if (this._autoOwed) {  // automatic reloads that waited for this load: one now
                    this._autoOwed = false;
                    this.scheduleReload();
                }
            }
        }
    }

    async _loadRuns(seq, { plot = true } = {}) {
        const filters = this.queryFilters();
        const plotKey = JSON.stringify(filters);
        if (plot) this._plotDirty = true;
        const withPlot = this._plotDirty || this._plotKey !== plotKey;
        this.state = 'loading';
        this.renderStatusLine('Loading...');
        if (withPlot && !this._plotWaitSince) this._plotWaitSince = Date.now();
        if (withPlot) this.renderPlotLoading(plotKey);
        let page;
        let plotData = null;
        try {
            [page, plotData] = await Promise.all([
                api.listRuns({
                    ...filters, sort: this.sort.field, order: this.sort.order,
                    limit: this.pageSize, offset: this.page * this.pageSize,
                }, { timeoutMs: this.loadTimeout() }),
                withPlot ? this.plotDataset(filters, plotKey, plot) : Promise.resolve(null),
                // The newest window seen (the rows ending before it are marked):
                // asked again with every dataset reload, since runs were stored.
                // Within the runs requests' deadline (it never fails, but it must not
                // hold the load either); a late answer still updates the summary and
                // the row marks (latestWindows.on).
                withPlot && typeof latestWindows !== 'undefined'
                    ? ResultsUI.within(latestWindows.load(null, { force: true }), this.loadTimeout())
                    : Promise.resolve(null),
            ]);
        } catch (error) {
            if (seq !== this._seq) return;
            this.state = 'error';
            this.loadError = error;
            this.renderWindowSummary();
            // Only a failed load that included the chart dataset makes the chart's data old.
            this._plotLoadFailed = withPlot;
            this._plotWaitSince = 0;
            if (error && error.name === 'TimeoutError') this._timeouts += 1;
            this.renderRuns();
            const retryMs = this.scheduleRetry(error);
            this.renderStatusLine(`Could not load runs: ${error.message}`
                + `${retryMs ? ` (retrying in ${Math.round(retryMs / 1000)} s)` : ''}`);
            this.renderPlotError(error, retryMs);
            return;
        }
        if (seq !== this._seq) return;

        if (plotData) {
            this.plotRuns = plotData.runs;
            this.plotTotal = plotData.total;
            this._plotKey = plotKey;
            this._plotLoadedAt = Date.now();
            this._plotDirty = false;
            this._plotBehind = false;
            this._plotUndrawn = true;  // drawn below, or by the load that takes over
            this._plotWaitSince = 0;
            if (plotKey === '{}' && plotData.runs.length >= plotData.total) {
                // Every run, unfiltered: the strategies known from runs are exactly
                // theirs now (one whose runs were all deleted leaves the filter).
                this._strategyIds = new Set(plotData.runs.map(r => r && r.strategy_id).filter(Boolean));
            }
            if (this._plotTimer) {  // a pending catch-up is measured from this load now
                clearTimeout(this._plotTimer);
                this._plotTimer = null;
            }
        }
        this.total = page && Number.isFinite(Number(page.total)) ? Number(page.total) : 0;
        if (page && Array.isArray(page.runs) && !page.runs.length && this.page > 0 && this.total > 0) {
            // The page emptied (runs were deleted): show the last page instead.
            // That load draws the chart from the dataset applied here.
            this.page = Math.max(0, Math.ceil(this.total / this.pageSize) - 1);
            this.loadRuns({ plot: false });
            return;
        }
        this.runs = this.sortRows((page && page.runs) || []);
        const live = new Set(this.plotRuns.map(r => r.id).concat(this.runs.map(r => r.id)));
        [...this.selected].forEach((id) => { if (!live.has(id)) this.selected.delete(id); });

        // The batch's own Pareto front is part of this load: 'ready' (and the
        // chart's front source) only once it has answered, so nothing reads a
        // browser-computed front in between.
        const draw = this._plotUndrawn;
        if (draw) {
            await this.loadServerPareto(seq);
            if (seq !== this._seq) return;
        }
        this.state = 'ready';
        this.loadError = null;
        this._retries = 0;
        this._timeouts = 0;
        this._plotLoadFailed = false;

        if (draw) this.computeWindowView();  // the dataset drawn below (applied by this load or the one before)
        this.renderWindowSummary();
        this.renderRuns();
        if (draw) {
            this._plotUndrawn = false;
            this.populateStrategyFilter();
            this.populateCorrelatorParams();
            this.updateCorrelator();
        } else if (this._noteFailed) {
            this.updateCorrelator();  // its note no longer reports a failure that is over
        }
        this.updateCompareBar();
        const now = new Date();
        this.renderStatusLine(this._plotBehind
            ? `Updated ${fmt.time(now)} \u00b7 chart data from ${fmt.time(new Date(this._plotLoadedAt))} `
                + `(refreshed at most every ${Math.round(ResultsUI.PLOT_REFRESH_MS / 1000)} s while sweeps run)`
            : `Updated ${fmt.time(now)}`);
    }

    /**
     * Debounced reload after queue changes. The table page reloads at most
     * once per 4 s. The correlator dataset (up to PLOT_CAP runs in pages) is
     * refetched only when `withPlot` (a batch finished, runs were deleted) or
     * when it is PLOT_REFRESH_MS old; a skipped refetch is caught up by a
     * timer, so the chart never stays behind once the changes stop.
     *
     * Automatic reloads are coalesced, never superseding: while a load is in
     * flight the reload waits and runs once that load settles (with every
     * request that arrived meanwhile). Superseding it instead dropped each
     * slow load (over about 4 s) before it applied, so the chart stayed blank
     * for as long as a sweep kept sending progress.
     */
    scheduleReload(withPlot = false) {
        if (withPlot) this._reloadPlot = true;
        if (this._reloadTimer) return;
        const wait = Math.max(600, 4000 - (Date.now() - this._lastAutoReload));
        this._reloadTimer = setTimeout(() => {
            this._reloadTimer = null;
            if (this._busySeq) {  // loadRuns schedules it again when the load in flight settles
                this._autoOwed = true;
                return;
            }
            this._lastAutoReload = Date.now();
            const plot = this._reloadPlot || Date.now() - this._plotLoadedAt >= ResultsUI.PLOT_REFRESH_MS;
            this._reloadPlot = false;
            if (!plot) {
                this._plotBehind = true;
                this.schedulePlotCatchUp();
            }
            this.loadRuns({ plot });
        }, wait);
    }

    /** Delays of the automatic retries after a failed load (the last one repeats). */
    static RETRY_MS = [2000, 5000, 10000, 20000, 30000];

    /** A failure worth retrying by itself: no answer (network, restart) or a busy / failing server. */
    static transient(error) {
        const status = error && error.status;
        if (error && error.name === 'AbortError') return false;
        return !Number.isInteger(status) || status >= 500 || status === 408 || status === 429;
    }

    /**
     * Retry a failed load by itself (backing off) when the failure is
     * transient. Returns the delay in ms, or 0 when it is not retried (a 4xx
     * answer: the same request would be refused again).
     */
    scheduleRetry(error) {
        this.clearRetry();
        if (!ResultsUI.transient(error)) return 0;
        const steps = ResultsUI.RETRY_MS;
        const wait = steps[Math.min(this._retries, steps.length - 1)];
        this._retries += 1;
        this._retryAt = Date.now() + wait;
        this._retryTimer = setTimeout(() => {
            this._retryTimer = null;
            this._retryAt = 0;
            this.loadRuns({ plot: false });  // the dataset is refetched as long as it is owed
        }, wait);
        return wait;
    }

    clearRetry() {
        if (this._retryTimer) clearTimeout(this._retryTimer);
        this._retryTimer = null;
        this._retryAt = 0;
    }

    /** ms left until the automatic retry (0: none is scheduled). */
    retryLeftMs() {
        return this._retryTimer && this._retryAt ? Math.max(0, this._retryAt - Date.now()) : 0;
    }

    /**
     * Deadline of the next runs request: LOAD_TIMEOUT_MS, doubled after each
     * consecutive timeout (at most 4x, so 45 / 90 / 180 s). With one fixed
     * deadline, a backend that needs longer for every request (a 500-run page
     * on a heavily loaded machine) was retried for good and the chart never
     * appeared; before the deadline existed, it appeared once the load ended.
     */
    loadTimeout() {
        return ResultsUI.LOAD_TIMEOUT_MS * (2 ** Math.min(this._timeouts, 2));
    }

    /**
     * ``promise`` (one that never rejects), or ``fallback`` once ``ms`` passed
     * without it settling: for a request that only adds to a load (the newest
     * backtest window), so it cannot hold the load past its runs requests'
     * deadline.
     */
    static within(promise, ms, fallback = null) {
        let timer = null;
        const late = new Promise((resolve) => { timer = setTimeout(() => resolve(fallback), ms); });
        return Promise.race([promise, late]).finally(() => clearTimeout(timer));
    }

    /** One pending dataset refetch, PLOT_REFRESH_MS after the last one, if the chart is still behind. */
    schedulePlotCatchUp() {
        if (this._plotTimer) return;
        const wait = Math.max(0, ResultsUI.PLOT_REFRESH_MS - (Date.now() - this._plotLoadedAt));
        this._plotTimer = setTimeout(() => {
            this._plotTimer = null;
            if (this._plotBehind) this.scheduleReload(true);
        }, wait);
    }

    onRunsChanged(detail) {
        const deleted = (detail.deleted || []).map(String);
        if (this.filters.batch_id !== '' && deleted.includes(String(this.filters.batch_id))) {
            this.filters.batch_id = '';
            this.page = 0;
            this.syncFilterControls();
        }
        const ids = (detail.batchIds || []).map(String);
        if (this.filters.batch_id === '' || ids.includes(String(this.filters.batch_id)) || deleted.length) {
            this.scheduleReload(deleted.length > 0 || (detail.finished || []).length > 0);
        }
    }

    onSweepsLoaded(sweeps) {
        this.sweeps = Array.isArray(sweeps) ? sweeps : [];
        const select = document.getElementById('runsBatchFilter');
        if (!select) return;
        const current = String(this.filters.batch_id);
        select.innerHTML = '';
        const all = document.createElement('option');
        all.value = '';
        all.textContent = 'All runs';
        select.appendChild(all);
        this.sweeps.forEach((s) => {
            const opt = document.createElement('option');
            opt.value = String(s.id);
            opt.textContent = `#${s.id} ${s.name} (${s.sweep_mode}, ${s.status})`;
            opt.title = opt.textContent;
            select.appendChild(opt);
        });
        if (current !== '' && ![...select.options].some(o => o.value === current)) {
            const opt = document.createElement('option');
            opt.value = current;
            opt.textContent = `#${current}`;
            select.appendChild(opt);
        }
        select.value = current;
    }

    populateStrategyFilter() {
        const select = document.getElementById('runsStrategyFilter');
        if (!select) return;
        const ids = new Set();
        const lib = (typeof strategyUI !== 'undefined' && strategyUI.strategies) || [];
        lib.forEach(s => s.strategy_id && ids.add(s.strategy_id));
        this.plotRuns.forEach(r => r.strategy_id && this._strategyIds.add(r.strategy_id));
        this._strategyIds.forEach(id => ids.add(id));
        if (this.filters.strategy_id) ids.add(this.filters.strategy_id);
        const current = this.filters.strategy_id;
        select.innerHTML = '';
        const all = document.createElement('option');
        all.value = '';
        all.textContent = 'All strategies';
        select.appendChild(all);
        [...ids].sort().forEach((id) => {
            const opt = document.createElement('option');
            opt.value = id;
            opt.textContent = id;
            select.appendChild(opt);
        });
        select.value = current;
    }

    /** "Results: show batch N" from the queue (View runs / View Pareto / Errors). */
    show({ batchId = null, pareto = false, status = '', objectives = [] } = {}) {
        if (batchId === null || batchId === undefined) return;
        this.filters = { batch_id: String(batchId), strategy_id: '', status: status || '' };
        this.page = 0;
        this.syncFilterControls();
        if (pareto) {
            const metrics = (objectives || []).map(o => o.metric).filter(k => metricCatalog.has(k));
            if (metrics.length >= 2) {
                this._pendingAxes = { x: metrics[1], y: metrics[0] };
            }
            const toggle = document.getElementById('paretoToggle');
            if (toggle) toggle.checked = true;
        }
        const panel = document.getElementById('resultsPanel');
        if (panel && panel.scrollIntoView) panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
        this.loadRuns();
    }

    /** The batch's own front (GET /api/sweeps/{id}/pareto) when the filter is a pareto sweep. */
    async loadServerPareto(seq) {
        this.serverPareto = null;
        const batchId = this.filters.batch_id;
        if (batchId === '') return;
        const sweep = this.sweeps.find(s => String(s.id) === String(batchId));
        if (!sweep || (sweep.sweep_mode !== 'pareto' && sweep.pareto_size == null)) return;
        try {
            const res = await api.getPareto(batchId, null, { timeoutMs: this.loadTimeout() });
            if (seq !== this._seq || !res || !Array.isArray(res.front)) return;
            // ranks are 0-based (0 = the front); crowding null = a boundary point
            // (infinite distance); total = completed member runs considered.
            const num = (v) => (v === null || v === undefined || !Number.isFinite(Number(v)) ? null : Number(v));
            const ranks = {};
            Object.entries(res.ranks && typeof res.ranks === 'object' ? res.ranks : {}).forEach(([id, r]) => {
                if (num(r) !== null) ranks[String(id)] = num(r);
            });
            const crowding = {};
            Object.entries(res.crowding && typeof res.crowding === 'object' ? res.crowding : {}).forEach(([id, c]) => {
                crowding[String(id)] = num(c);
            });
            this.serverPareto = {
                batchId: String(batchId),
                ids: new Set(res.front.map(r => r.id)),
                front: res.front,
                objectives: Array.isArray(res.objectives) ? res.objectives : [],
                excluded: num(res.excluded_count),
                total: num(res.total),
                ranks,
                crowding,
            };
        } catch (error) {
            this.serverPareto = { batchId: String(batchId), error };
        }
    }

    // ------------------------------------------------------------------
    // Table
    // ------------------------------------------------------------------

    static sortValue(run, field) {
        if (field === 'strategy_id' || field === 'status' || field === 'data_source') {
            const v = run[field];
            return v === null || v === undefined || v === '' ? null : String(v);
        }
        if (field === 'created_at' || field === 'updated_at') {
            const d = fmt.parseTime(run[field]);
            return d ? d.getTime() : null;
        }
        return fmt.num(run[field]);
    }

    /**
     * Order the page the way the header says. Contract backends already sort
     * server-side, so this is a stable no-op there; nulls are last either way.
     */
    sortRows(rows) {
        const { field, order } = this.sort;
        const dir = order === 'asc' ? 1 : -1;
        return rows
            .map((run, i) => ({ run, i, v: ResultsUI.sortValue(run, field) }))
            .sort((a, b) => {
                if (a.v === null && b.v === null) return a.i - b.i;
                if (a.v === null) return 1;
                if (b.v === null) return -1;
                if (a.v < b.v) return -dir;
                if (a.v > b.v) return dir;
                return a.i - b.i;
            })
            .map(x => x.run);
    }

    toggleSort(field) {
        if (this.sort.field === field) {
            this.sort.order = this.sort.order === 'asc' ? 'desc' : 'asc';
        } else {
            // A metric starts with its best values first.
            const m = metricCatalog.get(field);
            this.sort = { field, order: m && m.direction === 'minimize' ? 'asc' : 'desc' };
            if (field === 'strategy_id' || field === 'status') this.sort.order = 'asc';
        }
        this.page = 0;
        this.renderHead();
        this.loadRuns({ plot: false });
    }

    renderHead() {
        const head = document.getElementById('runsTableHead');
        if (!head) return;
        const tr = document.createElement('tr');
        ResultsUI.COLUMNS.forEach((col) => {
            const th = document.createElement('th');
            th.scope = 'col';
            th.className = `col-${col.key}`;
            if (col.key === 'select') {
                const span = document.createElement('span');
                span.className = 'sr-only';
                span.textContent = 'Compare';
                th.appendChild(span);
            } else if (col.sortable) {
                const active = this.sort.field === col.key;
                th.setAttribute('aria-sort', active ? (this.sort.order === 'asc' ? 'ascending' : 'descending') : 'none');
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'th-sort';
                btn.dataset.sort = col.key;
                btn.textContent = col.label;
                btn.title = col.metric ? `Sort by ${metricCatalog.label(col.key)}` : `Sort by ${col.label}`;
                if (col.key === 'trade_count') btn.title += ' (trades, or traded sessions for session-based stats)';
                // The backend's own definition of the metric (/api/metrics), e.g. MAR.
                const about = col.metric && typeof metricCatalog.description === 'function' ? metricCatalog.description(col.key) : '';
                if (about) btn.title += `\n${about}`;
                const arrow = document.createElement('span');
                arrow.className = 'sort-arrow';
                arrow.setAttribute('aria-hidden', 'true');
                arrow.textContent = active ? (this.sort.order === 'asc' ? '\u25b2' : '\u25bc') : '';
                btn.appendChild(arrow);
                // Drawdowns are magnitudes shown as losses: name the order by size,
                // since "ascending" lists -0.03% before -0.62%.
                if (ResultsUI.DRAWDOWN_METRICS.includes(col.key)) {
                    const order = active && this.sort.order === 'desc' ? 'largest drawdown first' : 'smallest drawdown first';
                    btn.title = active
                        ? `Sorted: ${order} (click for the ${this.sort.order === 'asc' ? 'largest' : 'smallest'} first)`
                        : `Sort by ${metricCatalog.label(col.key)}: smallest drawdown first`;
                    if (active) {
                        const note = document.createElement('span');
                        note.className = 'sort-note';
                        note.textContent = this.sort.order === 'asc' ? 'smallest first' : 'largest first';
                        btn.appendChild(note);
                    }
                }
                th.appendChild(btn);
            } else {
                th.textContent = col.label;
            }
            tr.appendChild(th);
        });
        head.innerHTML = '';
        head.appendChild(tr);
    }

    /** Run statuses of a backtest that has no result yet. */
    static IN_PROGRESS_RUN_STATUSES = ['pending', 'queued', 'running'];

    isFailed(run) {
        return run.status === 'failed' || (!!run.error_message && run.error_message !== 'None' && run.status !== 'completed');
    }

    /**
     * The Sweep cell. In a sweep-filtered view a run another sweep produced
     * is a cached result this sweep reused: "#1 (cached)". A run's batch is
     * the sweep that last backtested it, so a run of a LATER sweep (a higher
     * id) was backtested again after this sweep stored its result, e.g. by
     * an overwrite sweep: "#7 (re-run)". The note sits under the number.
     */
    batchCell(run) {
        const e = (v) => this.escape(v);
        if (run.batch_id == null) return fmt.DASH;
        const filter = this.filters.batch_id;
        if (filter !== '' && String(filter) !== String(run.batch_id)) {
            const later = Number(run.batch_id) > Number(filter);
            const title = later
                ? `Result since re-run by the later sweep ${this.sweepLabel(run.batch_id)}: it backtested these `
                    + `settings again after sweep #${filter} stored them, and its result is the one kept`
                : `Result reused from sweep ${this.sweepLabel(run.batch_id)} (cached: not backtested again for sweep #${filter})`;
            return `<span class="cell-cached" title="${e(title)}">#${e(run.batch_id)} `
                + `<span class="cell-note">(${later ? 're-run' : 'cached'})</span></span>`;
        }
        return `<span title="${e(this.sweepLabel(run.batch_id))}">#${e(run.batch_id)}</span>`;
    }

    sweepLabel(batchId) {
        const s = this.sweeps.find(x => String(x.id) === String(batchId));
        return s ? `#${s.id} ${s.name}` : `#${batchId}`;
    }

    /** Strategy name from the library (ID on a second line and in the tooltip), else the ID. */
    strategyCell(run) {
        const e = (v) => this.escape(v);
        const id = run.strategy_id || '';
        const name = ResultsUI.strategyName(id);
        if (!name) return `<span class="cell-strategy" title="Strategy ID ${e(id)} (not in the library)">${e(id || fmt.DASH)}</span>`;
        return `<span class="cell-strategy" title="${e(name)}\nStrategy ID ${e(id)}">`
            + `<span class="cell-strategy-name">${e(name)}</span><code class="cell-strategy-id">${e(id)}</code></span>`;
    }

    // ------------------------------------------------------------------
    // Backtest windows (the platform sessions each run covered)
    // ------------------------------------------------------------------

    /**
     * The windows of the runs in view: the completed runs matching the
     * filters (the chart's dataset), per data source. Each source's
     * reference end is the newest window seen: the newest in view, or the
     * newest stored run of that source (GET /api/runs/latest-window) when
     * that is later. A run ending before it covers fewer sessions.
     */
    computeWindowView() {
        const groups = new Map();
        (this.plotRuns || []).forEach((run) => {
            if (!run || run.status !== 'completed') return;
            const source = run.data_source || 'unknown';
            if (!groups.has(source)) groups.set(source, []);
            groups.get(source).push(run);
        });
        const view = new Map();
        groups.forEach((runs, source) => {
            const head = runs.reduce((best, r) => windowFmt.newer(best, r), null);
            view.set(source, { source, runs, head, ...this.windowReference(source, head) });
        });
        this._windowView = view;
        // Asked once for a source in view that is not the client's own (an imported mock run, say).
        if (typeof latestWindows !== 'undefined') {
            view.forEach((_, source) => {
                if ((source === 'live' || source === 'mock') && !latestWindows.bySource.has(source)) {
                    latestWindows.load(source);
                }
            });
        }
        this._windowSignature = JSON.stringify([...view.values()].map(g => [g.source, g.end]));
        return view;
    }

    /** {end, latest}: the reference end of ``source`` (YYYY-MM-DD or null) and the newest window seen. */
    windowReference(source, head = null) {
        const seen = typeof latestWindows !== 'undefined' && (source === 'live' || source === 'mock')
            ? latestWindows.get(source) : null;
        const latest = windowFmt.newer(head, windowFmt.known(seen) ? seen : null);
        return { end: latest ? latest.window_to : null, latest };
    }

    /** The reference of a run's source (from the view, else the newest window seen). */
    windowRefFor(run) {
        const source = (run && run.data_source) || 'unknown';
        const group = this._windowView && this._windowView.get(source);
        return group || { source, runs: [], head: null, ...this.windowReference(source) };
    }

    /**
     * The window note under a completed run's status: "ends Dec 18" (amber)
     * when its window ends before the newest one seen, "no window" (grey)
     * when none is recorded while other runs of its source have one.
     * Nothing for a run on the newest window, or a run that did not complete.
     */
    windowState(run) {
        if (!run || run.status !== 'completed') return '';
        const ref = this.windowRefFor(run);
        if (!ref.end) return '';
        if (!windowFmt.known(run)) return 'unknown';
        return run.window_to < ref.end ? 'older' : '';
    }

    windowNote(run) {
        const state = this.windowState(run);
        if (!state) return '';
        const e = (v) => this.escape(v);
        const ref = this.windowRefFor(run);
        if (state === 'unknown') {
            return `<span class="cell-note window-note is-unknown" title="${e('No backtest window is recorded for this run '
                + '(stored before windows were kept, or imported without the platform answer), so it may end before '
                + `the newest window seen, ${windowFmt.date(ref.end)}.`)}">no window</span>`;
        }
        if (!ref.end || run.window_to >= ref.end) return '';
        const sameYear = String(run.window_to).slice(0, 4) === String(ref.end).slice(0, 4);
        const latest = ref.latest && windowFmt.known(ref.latest) ? windowFmt.text(ref.latest) : windowFmt.date(ref.end);
        const title = `Backtest window ${windowFmt.text(run)}: it ends before the newest window seen (${latest}), `
            + 'so this run covers fewer sessions. A sweep reuses it from the cache as it is: tick "Overwrite '
            + 'existing runs" in the Sweep Builder to backtest it again over the newest window.';
        return `<span class="cell-note window-note is-older" title="${e(title)}">ends ${e(windowFmt.date(run.window_to, { year: !sameYear }))}</span>`;
    }

    /**
     * The one-line window summary above the chart and the table: the newest
     * window of the runs in view with its sessions and slippage, and, when
     * the runs differ, how many end before the newest window seen (those
     * rows are marked). One line per data source when the view mixes them.
     */
    renderWindowSummary() {
        const el = document.getElementById('resultsWindow');
        if (!el) return;
        const view = this._windowView;
        el.innerHTML = '';
        if (this.state === 'error' || !view || !view.size) {
            el.hidden = true;
            return;
        }
        const multi = view.size > 1;
        const lines = [...view.values()]
            .sort((a, b) => (a.source === 'live' ? -1 : 0) - (b.source === 'live' ? -1 : 0) || a.source.localeCompare(b.source))
            .map(group => this.windowLine(group, multi));
        lines.forEach(line => el.appendChild(line));
        el.hidden = false;
    }

    windowLine(group, multi) {
        const E = ResultsUI.el;
        const line = E('span', 'window-line');
        line.dataset.source = group.source;
        line.appendChild(E('strong', 'window-title', multi ? `Backtest window (${group.source}):` : 'Backtest window:'));
        const runs = group.runs;
        const known = runs.filter(r => windowFmt.known(r));
        const unknown = runs.length - known.length;
        const sample = this.plotTotal > this.plotRuns.length
            ? ` (the newest ${this.plotRuns.length.toLocaleString()} of ${this.plotTotal.toLocaleString()} matching runs are loaded)` : '';
        if (!known.length) {
            line.append(' ', E('span', 'window-none', `not recorded for ${runs.length === 1 ? 'this run' : `these ${fmt.runs(runs.length)}`} `
                + '(stored before backtest windows were kept, or imported without the platform answer).'));
            return line;
        }
        const head = group.head;
        const parts = [windowFmt.range(head.window_from, head.window_to)];
        const sessions = windowFmt.sessions(head.window_sessions);
        if (sessions) parts.push(sessions);
        const slips = [...new Set(known.map(r => r.slippage_setting).filter(v => v !== null && v !== undefined && v !== ''))];
        if (slips.length === 1) parts.push(`slippage ${windowFmt.slippage(slips[0])}`);
        else if (slips.length > 1) parts.push(`slippage ${slips.map(s => windowFmt.slippage(s)).join(' / ')} (differs)`);
        const range = E('span', 'window-range', parts.join(' \u00b7 '));
        const labels = [...new Set(known.map(r => r.window_label).filter(Boolean))];
        range.title = `The platform's backtest window${labels.length ? ` (${labels.join(' / ')})` : ''}: every backtest `
            + 'covers its full history, which grows by one session each trading day. Over the '
            + `${fmt.runs(runs.length)} completed in view${sample}.`;
        line.append(' ', range);

        const notes = [];
        const n = v => v.toLocaleString();
        const end = group.end;
        if (end && head.window_to < end) {
            const latest = group.latest && windowFmt.known(group.latest) ? windowFmt.text(group.latest) : windowFmt.date(end);
            notes.push(`${known.length === 1 ? 'This run ends' : `All ${n(known.length)} runs end`} before the newest `
                + `window seen (${latest}): ${known.length === 1 ? 'it covers' : 'they cover'} fewer sessions.`);
        } else {
            const older = known.filter(r => r.window_to < head.window_to);
            const other = known.filter(r => r.window_to >= head.window_to && windowFmt.key(r) !== windowFmt.key(head));
            if (older.length) {
                const ends = older.map(r => r.window_to).sort();
                const first = ends[0];
                const last = ends[ends.length - 1];
                const when = first === last ? `on ${windowFmt.date(first)}`
                    : `between ${windowFmt.date(first)} and ${windowFmt.date(last)}`;
                notes.push(`Windows differ: ${n(older.length)} ${older.length === 1 ? 'run ends' : 'runs end'} before `
                    + `${windowFmt.date(head.window_to)} (${when}); ${older.length === 1 ? 'it is' : 'they are'} marked in the table.`);
            }
            if (other.length) {
                notes.push(`${n(other.length)} ${other.length === 1 ? 'run covers' : 'runs cover'} another range of sessions `
                    + `ending ${windowFmt.date(head.window_to)}.`);
            }
        }
        if (unknown) {
            notes.push(`${n(unknown)} ${unknown === 1 ? 'run has' : 'runs have'} no recorded window.`);
        }
        if (notes.length) {
            const warn = E('span', 'window-warn', notes.join(' '));
            warn.title = 'The sweep cache does not look at the window: tick "Overwrite existing runs" in the Sweep '
                + 'Builder to backtest these combinations again over the newest window.';
            line.append(' ', warn);
        }
        return line;
    }

    renderRuns() {
        const tbody = document.getElementById('runsTableBody');
        if (!tbody) return;
        const e = (v) => this.escape(v);
        const cols = ResultsUI.COLUMNS.length;

        if (this.state === 'error') {
            tbody.innerHTML = `<tr class="table-state"><td colspan="${cols}">Could not load runs: ${e(this.loadError && this.loadError.message)}</td></tr>`;
            this.renderPager();
            return;
        }
        if (!this.runs.length) {
            const filtered = Object.values(this.filters).some(v => v !== '');
            const text = this.state === 'loading'
                ? 'Loading runs...'
                : (filtered ? 'No runs match these filters.' : 'No runs yet. Start a sweep in the Sweep Builder; its runs appear here when they finish.');
            tbody.innerHTML = `<tr class="table-state"><td colspan="${cols}">${e(text)}</td></tr>`;
            this.renderPager();
            return;
        }

        tbody.innerHTML = this.runs.map((run) => {
            const id = Number(run.id);
            const failed = this.isFailed(run);
            const source = run.data_source || 'unknown';
            const trades = fmt.num(run.trade_count);
            const session = run.stats_basis === 'session';
            const tradeCell = trades === null
                ? fmt.DASH
                : `${fmt.count(trades)}${session ? ' <span class="cell-note" title="Counted per traded session: the platform reported per-session statistics, not individual trades">sessions</span>' : ''}`
                  + (trades === 0 && !failed ? ' <span class="badge badge-warn" title="This run never filled an order">no fills</span>' : '');
            const windowState = this.windowState(run);
            return `
                <tr data-run="${id}"${failed ? ' class="row-failed"' : ''}${windowState ? ` data-window="${windowState}"` : ''}>
                    <td class="col-select"><input type="checkbox" data-select="${id}" ${this.selected.has(id) ? 'checked' : ''}
                        ${failed ? 'disabled title="Failed runs have no P&L curve"' : ''} aria-label="Select run ${id} for comparison"></td>
                    <td class="col-id">#${id}</td>
                    <td class="col-batch_id">${this.batchCell(run)}</td>
                    <td class="col-strategy_id">${this.strategyCell(run)}</td>
                    <td class="col-data_source"><span class="source-badge source-${e(source)}" title="${source === 'live' ? 'Backtested on the 0dtespx platform' : (source === 'mock' ? 'Synthetic result from the offline mock' : 'Stored before runs were tagged with their source')}">${e(source)}</span></td>
                    <td class="col-status"><span class="status-badge status-${e(run.status)}">${e(run.status)}</span>${this.windowNote(run)}</td>
                    <td class="col-total_pnl">${failed
                        ? `<span class="run-error" title="${e(ResultsUI.errorWords(run.error_message || run.last_error) || 'failed')}">error</span>`
                          + ` <button class="btn btn-sm btn-link run-why" type="button" data-action="why" data-id="${id}" aria-label="Why run ${id} failed">Why?</button>`
                        : fmt.usd(run.total_pnl)}</td>
                    <td class="col-cagr_pct">${fmt.pct(run.cagr_pct)}</td>
                    <td class="col-win_rate">${fmt.pct(run.win_rate, 1)}</td>
                    <td class="col-sharpe_ratio">${fmt.fixed(run.sharpe_ratio, 2)}</td>
                    <td class="col-mar_ratio">${fmt.fixed(run.mar_ratio, 2)}</td>
                    <td class="col-max_drawdown_pct">${fmt.drawdownPct(run.max_drawdown_pct)}</td>
                    <td class="col-trade_count">${tradeCell}</td>
                    <td class="col-actions">
                        <button class="btn btn-sm" type="button" data-action="view" data-id="${id}">View</button>
                        <button class="btn btn-sm btn-danger" type="button" data-action="delete" data-id="${id}" aria-label="Delete run ${id}">Delete</button>
                    </td>
                </tr>`;
        }).join('');
        this.renderPager();
    }

    renderPager() {
        const info = document.getElementById('runsPageInfo');
        const prev = document.getElementById('runsPrevPage');
        const next = document.getElementById('runsNextPage');
        const from = this.total ? this.page * this.pageSize + 1 : 0;
        const to = Math.min(this.total, this.page * this.pageSize + this.runs.length);
        if (info) {
            info.textContent = this.state === 'ready'
                ? (this.total ? `Showing ${from.toLocaleString()}\u2013${to.toLocaleString()} of ${this.total.toLocaleString()} runs` : '0 runs')
                : '';
        }
        if (prev) prev.disabled = this.page === 0;
        if (next) next.disabled = (this.page + 1) * this.pageSize >= this.total;
    }

    renderStatusLine(text) {
        const el = document.getElementById('resultsUpdated');
        if (el) el.textContent = text || '';
    }

    toggleSelected(runId, on) {
        if (!Number.isInteger(runId)) return;
        if (on) {
            if (this.selected.size >= ResultsUI.MAX_COMPARE && !this.selected.has(runId)) {
                alertModal.show('Compare runs', `Select at most ${ResultsUI.MAX_COMPARE} runs to compare.`);
                const box = document.querySelector(`input[data-select="${runId}"]`);
                if (box) box.checked = false;
                return;
            }
            this.selected.add(runId);
        } else {
            this.selected.delete(runId);
        }
        const box = document.querySelector(`input[data-select="${runId}"]`);
        if (box) box.checked = this.selected.has(runId);
        this.updateCompareBar();
        this.updateCorrelator();
    }

    updateCompareBar() {
        const btn = document.getElementById('compareRunsBtn');
        const clear = document.getElementById('clearRunSelectionBtn');
        if (btn) {
            btn.textContent = `Compare selected (${this.selected.size})`;
            btn.disabled = this.selected.size === 0;
        }
        if (clear) clear.disabled = this.selected.size === 0;
    }

    /** A stored failure reason in the builder's words (labels, structure names, no file paths). */
    static errorWords(text) {
        const raw = String(text ?? '').trim();
        if (!raw || raw === 'None') return '';
        return typeof StrategyUI !== 'undefined' && StrategyUI.userWarning ? StrategyUI.userWarning(raw) : raw;
    }

    async showError(runId) {
        const known = (this.runs || []).concat(this.plotRuns || []).find(r => r.id === runId);
        if (known) {
            alertModal.show(`Run #${runId} failed`, ResultsUI.errorWords(known.error_message || known.last_error) || 'No error recorded.');
            return;
        }
        try {
            const r = await api.getRun(runId);
            alertModal.show(`Run #${runId}`, ResultsUI.errorWords(r.error_message || r.last_error) || 'No error recorded.');
        } catch (error) {
            alertModal.show(`Run #${runId}`, `Could not load the run: ${error.message}`);
        }
    }

    async deleteRun(runId) {
        if (!(await alertModal.confirm('Delete Run', `Delete run #${runId}? This cannot be undone.`,
            { danger: true, okLabel: 'Delete' }))) {
            return;
        }
        try {
            await api.deleteRun(runId);
            this.selected.delete(runId);
            ResultsUI.cacheChanged('run deleted');
        } catch (error) {
            alertModal.show('Delete Run Failed', error.message);
        }
        await this.loadRuns();
    }

    /**
     * Stored runs are the sweep cache: deleting or importing them changes
     * what a new sweep would reuse. The Sweep Builder's backend plan listens
     * (cache:changed) and asks again.
     */
    static cacheChanged(reason) {
        document.dispatchEvent(new CustomEvent('cache:changed', { detail: { reason } }));
    }

    async deleteAllRuns() {
        // The confirmation states what the server will delete: every run.
        let total;
        try {
            const res = await api.listRuns({ limit: 1, offset: 0 });
            total = res && Number.isFinite(Number(res.total)) ? Number(res.total) : null;
        } catch (error) {
            alertModal.show('Delete Runs', `Could not count the runs: ${error.message}`);
            return;
        }
        if (!total) {
            alertModal.show('Results', 'There are no runs to delete.');
            return;
        }
        const filtered = Object.values(this.filters).some(v => v !== '');
        // Sweeps still running keep writing runs: the count is the one at this moment.
        const active = (this.sweeps || []).filter(sw => ['queued', 'running', 'paused'].includes(sw.status));
        let message = `Delete all ${total.toLocaleString()} runs in the database`
            + `${filtered ? ' (not only the filtered ones)' : ''}? This cannot be undone.`;
        if (active.length) {
            const list = active.slice(0, 5).map(sw => `#${sw.id} ${sw.name || ''} (${sw.status})`.trim()).join(', ');
            message += `\n\n${active.length} sweep${active.length === 1 ? ' is' : 's are'} still active (${list}`
                + `${active.length > 5 ? ', ...' : ''}). ${active.length === 1 ? 'It keeps' : 'They keep'} running: `
                + 'the runs stored up to now are deleted too, so the count can be higher by the time this runs, '
                + 'and new runs keep arriving afterwards.';
        }
        if (!(await alertModal.confirm('Delete All Runs', message, { danger: true, okLabel: 'Delete all' }))) {
            return;
        }
        let report = null;
        try {
            const res = await api.deleteRuns();
            this.selected.clear();
            this._strategyIds.clear();  // no run is left to know a strategy from
            ResultsUI.cacheChanged('runs deleted');
            // The backend's own count (it can differ from the confirmation's).
            const deleted = res && Number.isFinite(Number(res.deleted)) ? Number(res.deleted) : null;
            this.lastDelete = { deleted, asked: total };
            report = deleted !== null
                ? `Deleted ${deleted.toLocaleString()} run${deleted === 1 ? '' : 's'}.`
                  + `${deleted !== total ? ` (${total.toLocaleString()} were counted when you confirmed.)` : ''}`
                  + `${active.length ? ' Active sweeps keep adding new runs.' : ''}`
                : 'All runs were deleted.';
        } catch (error) {
            alertModal.show('Delete Runs Failed', error.message);
        }
        this.page = 0;
        await this.loadRuns();
        if (report) alertModal.show('Delete All Runs', report);
    }

    // ------------------------------------------------------------------
    // Correlator + Pareto front
    // ------------------------------------------------------------------

    /** Option value "metric:<key>" or "param:<name>". */
    static parseAxis(value) {
        const text = String(value || '');
        const i = text.indexOf(':');
        if (i < 0) return text ? { kind: metricCatalog.has(text) ? 'metric' : 'param', key: text } : null;
        return { kind: text.slice(0, i), key: text.slice(i + 1) };
    }

    axisTitle(axis) {
        if (!axis) return '';
        if (axis.kind === 'metric') {
            const label = metricCatalog.axisLabel(axis.key);
            // Drawdowns are plotted as losses (negative), like the table shows them.
            return ResultsUI.isDrawdown(axis) ? `${label}, as a loss` : label;
        }
        return ResultsUI.paramLabel(axis.key);
    }

    /** Catalog label of a strategy parameter (the raw name when the catalog lacks it). */
    static paramLabel(name) {
        if (typeof strategyUI !== 'undefined' && strategyUI && typeof strategyUI.paramLabel === 'function') {
            return strategyUI.paramLabel(name);
        }
        return String(name);
    }

    /** Drawdown metrics are magnitudes (>= 0) shown everywhere as losses. */
    static DRAWDOWN_METRICS = ['max_drawdown', 'max_drawdown_pct'];

    static isDrawdown(axis) {
        return !!axis && axis.kind === 'metric' && ResultsUI.DRAWDOWN_METRICS.includes(axis.key);
    }

    /** The plotted coordinate of a value: drawdowns as negative numbers, the rest as is. */
    static plotValue(axis, value) {
        if (ResultsUI.isDrawdown(axis) && typeof value === 'number') return value === 0 ? 0 : -Math.abs(value);
        return value;
    }

    populateCorrelatorParams() {
        const xSelect = document.getElementById('xParam');
        const ySelect = document.getElementById('yParam');
        const colorSelect = document.getElementById('colorMetric');
        if (!xSelect || !ySelect || !colorSelect) return;

        const params = new Set();
        (this.plotRuns || []).forEach((run) => {
            if (run && run.params && typeof run.params === 'object') Object.keys(run.params).forEach(k => params.add(k));
            if (run && run.entry_mode) params.add('ENTRY_MODE');
            if (run && run.entry_window_start) params.add('ENTRY_TIME_START');
            if (run && run.entry_window_end) params.add('ENTRY_TIME_END');
            if (run && run.entry_window_minutes != null) params.add('ENTRY_WINDOW_MINUTES');
        });
        const metrics = metricCatalog.metrics;

        const keep = (select, fallback) => select.value || fallback;
        const pending = this._pendingAxes;
        this._pendingAxes = null;
        const wantX = pending ? `metric:${pending.x}` : keep(xSelect, 'metric:max_drawdown_pct');
        const wantY = pending ? `metric:${pending.y}` : keep(ySelect, 'metric:total_pnl');
        const wantColor = colorSelect.dataset.ready ? colorSelect.value : 'metric:sharpe_ratio';
        if (pending) this._dirChosen = { x: false, y: false };

        const paramNames = [...params].sort();
        // The options a select should hold, as [value, label] pairs.
        const wanted = withNone => [].concat(
            withNone ? [['', 'None']] : [],
            metrics.map(m => [`metric:${m.key}`, metricCatalog.axisLabel(m.key)]),
            withNone ? [] : paramNames.map(p => [`param:${p}`, ResultsUI.paramLabel(p)]),
        );
        const fill = (select, withNone) => {
            const options = wanted(withNone);
            const current = [...select.options].map(o => [o.value, o.textContent]);
            // Rebuild only when the option set changed: an automatic refresh
            // during a sweep must not reset an open dropdown.
            if (JSON.stringify(current) === JSON.stringify(options)) return false;
            select.innerHTML = '';
            if (withNone) {
                const none = document.createElement('option');
                none.value = '';
                none.textContent = 'None';
                select.appendChild(none);
            }
            const mg = document.createElement('optgroup');
            mg.label = 'Metrics';
            metrics.forEach((m) => {
                const opt = document.createElement('option');
                opt.value = `metric:${m.key}`;
                opt.textContent = metricCatalog.axisLabel(m.key);
                mg.appendChild(opt);
            });
            select.appendChild(mg);
            if (!withNone && paramNames.length) {
                const pg = document.createElement('optgroup');
                pg.label = 'Parameters';
                paramNames.forEach((p) => {
                    const opt = document.createElement('option');
                    opt.value = `param:${p}`;
                    opt.textContent = ResultsUI.paramLabel(p);
                    opt.title = p;
                    pg.appendChild(opt);
                });
                select.appendChild(pg);
            }
            return true;
        };
        const rebuilt = [fill(xSelect, false), fill(ySelect, false), fill(colorSelect, true)];
        colorSelect.dataset.ready = '1';
        if (!pending && !rebuilt.some(Boolean)) return;

        const pick = (select, value, fallback) => {
            const has = (v) => [...select.options].some(o => o.value === v);
            if (has(value)) select.value = value;
            else if (has(fallback)) select.value = fallback;
            else if (select.options.length) select.selectedIndex = 0;
        };
        pick(xSelect, wantX, 'metric:max_drawdown_pct');
        pick(ySelect, wantY, 'metric:total_pnl');
        pick(colorSelect, wantColor, '');
    }

    /** Numeric value of an axis for a run, a category string for text params, or null. */
    axisValue(run, axis) {
        if (!axis) return null;
        if (axis.kind === 'metric') return fmt.num(run[axis.key]);
        const raw = run.params ? run.params[axis.key] : undefined;
        if (raw === null || raw === undefined || raw === '') return null;
        if (typeof raw === 'number') return Number.isFinite(raw) ? raw : null;
        if (typeof raw === 'boolean') return String(raw);
        if (Array.isArray(raw)) return raw.join(',');
        if (typeof raw === 'object') return JSON.stringify(raw);
        const n = fmt.num(raw);
        return n !== null ? n : String(raw);
    }

    axisDisplay(axis, value) {
        if (value === null || value === undefined) return fmt.DASH;
        if (axis.kind === 'metric') return metricCatalog.format(axis.key, value);
        return String(value);
    }

    /**
     * Non-dominated points for two objectives. ``dirX``/``dirY``: "maximize" or
     * "minimize". A point is on the front when no other point is at least as
     * good on both axes and strictly better on one; identical points share the
     * front. Returned in staircase order. O(n log n).
     */
    static paretoFront(points, dirX, dirY) {
        const t = points
            .filter(p => Number.isFinite(p.x) && Number.isFinite(p.y))
            .map(p => ({ p, a: dirX === 'maximize' ? -p.x : p.x, b: dirY === 'maximize' ? -p.y : p.y }));
        t.sort((u, v) => (u.a - v.a) || (u.b - v.b));
        const front = [];
        let bestB = Infinity;
        let i = 0;
        while (i < t.length) {
            let j = i;
            while (j < t.length && t[j].a === t[i].a) j += 1;
            const bmin = t[i].b;
            if (bmin < bestB) {
                for (let k = i; k < j && t[k].b === bmin; k += 1) front.push(t[k].p);
                bestB = bmin;
            }
            i = j;
        }
        return front;
    }

    static darkLayout(extra = {}) {
        const axis = () => ({
            gridcolor: '#232a35',
            zerolinecolor: '#46566d',
            linecolor: '#334052',
            tickfont: { color: '#8b96a5', size: 11 },
            title: { font: { color: '#b4bfcc', size: 12 }, standoff: 12 },
            automargin: true,
        });
        const base = {
            paper_bgcolor: 'rgba(0,0,0,0)',
            plot_bgcolor: '#0e1218',
            font: { family: 'JetBrains Mono, Cascadia Code, Consolas, monospace', color: '#e6ebf2', size: 12 },
            margin: { l: 64, r: 24, t: 40, b: 56, pad: 4 },
            xaxis: axis(),
            yaxis: axis(),
            legend: { font: { color: '#b4bfcc' }, bgcolor: 'rgba(0,0,0,0)', orientation: 'h', y: -0.22 },
            hoverlabel: { bgcolor: '#12161d', bordercolor: '#334052', font: { color: '#e6ebf2' } },
            separators: '.,',
        };
        const merge = (a, b) => {
            Object.keys(b).forEach((k) => {
                if (b[k] && typeof b[k] === 'object' && !Array.isArray(b[k]) && a[k] && typeof a[k] === 'object') merge(a[k], b[k]);
                else a[k] = b[k];
            });
            return a;
        };
        return merge(base, extra);
    }

    /**
     * Dollar ticks with the sign first, the way the table writes money
     * ("-$10,000", not "$-10k"): d3-format's currency type.
     */
    static USD_TICKS = { tickformat: '$,~f' };

    /** Tick format of a metric axis: "$" on dollar values, "%" after percentages. */
    static axisTicks(axis) {
        if (!axis || axis.kind !== 'metric') return {};
        const unit = metricCatalog.unit(axis.key);
        if (unit === 'usd') return Object.assign({}, ResultsUI.USD_TICKS);
        if (unit === 'percent') return { ticksuffix: '%' };
        return {};
    }

    /** Metric labels of the run detail / compare rows that have a catalog description (tooltip). */
    static LABEL_METRICS = { 'Calmar ratio': 'calmar_ratio', 'MAR ratio': 'mar_ratio' };

    static labelDescription(label) {
        const key = ResultsUI.LABEL_METRICS[label];
        if (!key || typeof metricCatalog === 'undefined' || typeof metricCatalog.description !== 'function') return '';
        return metricCatalog.description(key) || '';
    }

    /**
     * No ``responsive``: its window-resize handler (Plots.resize) drops the
     * layout's own height and sizes the chart to its box, which has no height
     * of its own, so a 500 px chart collapsed to the box's 120 px min-height.
     * Charts get their width from their box instead (draw / watchSize) and
     * always keep the height their layout gives.
     */
    static plotConfig() {
        return { displaylogo: false, modeBarButtonsToRemove: ['lasso2d', 'select2d'] };
    }

    updateCorrelator() {
        const xSel = document.getElementById('xParam');
        const ySel = document.getElementById('yParam');
        const cSel = document.getElementById('colorMetric');
        if (!xSel || !ySel) return;
        const x = ResultsUI.parseAxis(xSel.value);
        const y = ResultsUI.parseAxis(ySel.value);
        const colorKey = cSel && cSel.value ? ResultsUI.parseAxis(cSel.value).key : '';
        const note = document.getElementById('correlatorNote');
        const status = document.getElementById('paretoStatus');
        if (!x || !y) return;

        // Direction selects follow the metric catalog unless the user chose one.
        const dirX = document.getElementById('paretoDirX');
        const dirY = document.getElementById('paretoDirY');
        if (dirX && !this._dirChosen.x && x.kind === 'metric') dirX.value = metricCatalog.direction(x.key);
        if (dirY && !this._dirChosen.y && y.kind === 'metric') dirY.value = metricCatalog.direction(y.key);
        // A drawdown axis is drawn as losses, so "lower" would read backwards: name it by size.
        [[dirX, x], [dirY, y]].forEach(([sel, axis]) => {
            if (!sel) return;
            const dd = ResultsUI.isDrawdown(axis);
            const words = dd
                ? { maximize: 'larger drawdown is better', minimize: 'smaller drawdown is better' }
                : { maximize: 'higher is better', minimize: 'lower is better' };
            [...sel.options].forEach((o) => { if (words[o.value] && o.textContent !== words[o.value]) o.textContent = words[o.value]; });
        });

        const points = [];
        let noMar = 0;       // completed runs without MAR (no drawdown or unknown CAGR): not a failure
        let failed = 0;      // status failed (or an error on a run that never completed)
        let pending = 0;     // still queued / running: no result yet
        const other = {};    // any other non-completed status, by status
        let missing = 0;
        (this.plotRuns || []).forEach((run) => {
            if (!run) return;
            if (run.status && run.status !== 'completed') {
                if (this.isFailed(run)) failed += 1;
                else if (ResultsUI.IN_PROGRESS_RUN_STATUSES.includes(run.status)) pending += 1;
                else other[run.status] = (other[run.status] || 0) + 1;
                return;
            }
            const xv = this.axisValue(run, x);
            const yv = this.axisValue(run, y);
            if (xv === null || yv === null) {
                missing += 1;
                if ((x.kind === 'metric' && x.key === 'mar_ratio' && xv === null)
                    || (y.kind === 'metric' && y.key === 'mar_ratio' && yv === null)) noMar += 1;
                return;
            }
            points.push({ run, x: xv, y: yv, c: colorKey ? fmt.num(run[colorKey]) : null });
        });
        const categorical = {
            x: points.some(p => typeof p.x === 'string'),
            y: points.some(p => typeof p.y === 'string'),
        };
        if (categorical.x) points.forEach((p) => { p.x = String(p.x); });
        if (categorical.y) points.forEach((p) => { p.y = String(p.y); });

        // Pareto front: the sweep's own (server) front for Pareto batches,
        // otherwise computed here when both axes are metrics.
        const toggle = document.getElementById('paretoToggle');
        const bothMetrics = x.kind === 'metric' && y.kind === 'metric';
        const server = this.serverPareto && !this.serverPareto.error
            && this.serverPareto.batchId === String(this.filters.batch_id) ? this.serverPareto : null;
        // A parameter axis has no "better" direction: the front of the two
        // axes does not exist, so the checkbox is off (dimmed) unless the
        // sweep's own front can be marked. Its checked state is kept.
        const paretoUsable = bothMetrics || !!server;
        if (toggle) {
            toggle.disabled = !paretoUsable;
            const label = toggle.closest('label');
            if (label) {
                if (label.dataset.title === undefined) label.dataset.title = label.title || '';
                label.classList.toggle('is-disabled', !paretoUsable);
                label.title = paretoUsable ? label.dataset.title
                    : 'A Pareto front needs two metric axes: one of the axes is a parameter.';
            }
        }
        const wantFront = !!(toggle && toggle.checked) && paretoUsable;
        let front = [];
        let staircase = [];
        let frontSource = null;
        if (wantFront && server) {
            front = points.filter(p => server.ids.has(p.run.id));
            frontSource = 'server';
            const objs = server.objectives || [];
            if (objs.length === 2 && bothMetrics) {
                const ox = objs.find(o => o.metric === x.key);
                const oy = objs.find(o => o.metric === y.key);
                if (ox && oy && ox !== oy) {
                    staircase = ResultsUI.paretoFront(front, ox.direction, oy.direction);
                }
            }
        } else if (wantFront && bothMetrics) {
            front = ResultsUI.paretoFront(points, dirX ? dirX.value : 'maximize', dirY ? dirY.value : 'maximize');
            staircase = front;
            frontSource = 'client';
        }
        if (dirX) dirX.disabled = !bothMetrics || frontSource === 'server';
        if (dirY) dirY.disabled = !bothMetrics || frontSource === 'server';
        this._front = front.map(p => p.run.id);
        this._frontSource = frontSource;

        const plotEl = document.getElementById('correlatorPlot');
        // Nothing to plot because the runs for these filters have not arrived (the first
        // load, new filters): a control changed meanwhile keeps the Loading line, or the
        // failed load's message with its Retry, instead of "No runs to plot yet".
        if (!points.length && this.plotPending()) {
            if (status) { status.textContent = ''; status.hidden = true; }
            if (note) note.textContent = '';
            this._noteFailed = false;
            if (plotEl && this.chartsAvailable(plotEl)) this.renderPlotPending(plotEl);
            else this.chartGone();
            return;
        }

        const without = (n) => `${fmt.count(n)} run${n === 1 ? '' : 's'} without MAR (no drawdown or unknown CAGR) not ranked`;
        if (status) {
            if (!(toggle && toggle.checked) || !points.length) {
                // Nothing plotted (or no front asked for): no "0 of 0 run(s)" line.
                status.textContent = '';
            } else if (frontSource === 'server') {
                // Worded like the queue cards: "MAR ratio (max), Max drawdown % (min)".
                const objs = (server.objectives || []).map(o => (typeof QueueUI !== 'undefined'
                    ? QueueUI.objectiveText(o.metric, o.direction)
                    : `${metricCatalog.label(o.metric)} (${o.direction === 'minimize' ? 'min' : 'max'})`)).join(', ');
                // One sentence: the sweep's front out of its completed runs; the
                // plotted share only when it differs (filters, axes without values).
                const of = server.total !== null && server.total !== undefined ? server.total : points.length;
                let text = `Pareto front of the sweep: ${fmt.count(server.front.length)} of ${fmt.runs(of)} (${objs || 'sweep objectives'})`;
                const extra = [];
                if (front.length !== server.front.length) extra.push(`${fmt.count(front.length)} of them plotted with these axes and filters`);
                if (server.excluded) {
                    extra.push((server.objectives || []).some(o => o.metric === 'mar_ratio')
                        ? without(server.excluded)
                        : `${fmt.count(server.excluded)} without a value for every objective left out`);
                }
                status.textContent = `${text}${extra.length ? `; ${extra.join('; ')}` : ''}.`;
            } else if (frontSource === 'client') {
                status.textContent = `Pareto front of the two axes: ${fmt.count(front.length)} of ${fmt.runs(points.length)}`
                    + `${noMar ? `; ${without(noMar)}` : ''}.`;
            } else {
                status.textContent = 'Choose two metrics as axes to see their Pareto front.';
            }
            if (this.serverPareto && this.serverPareto.error && frontSource === 'client' && status.textContent) {
                const why = this.serverPareto.error.message ? `: ${this.serverPareto.error.message}` : '';
                status.textContent += ` (The sweep's own front could not be loaded${why}; computed here instead.)`;
            }
            status.hidden = !status.textContent;
        }

        if (note) {
            const parts = [`${fmt.runs(points.length)} plotted`];
            if (this.plotTotal > this.plotRuns.length) parts.push(`newest ${this.plotRuns.length.toLocaleString()} of ${this.plotTotal.toLocaleString()} loaded`);
            if (failed) parts.push(`${fmt.plural(failed, 'failed run')} not plotted`);
            if (pending) parts.push(`${fmt.runs(pending)} still in progress not plotted yet`);
            Object.entries(other).forEach(([status, n]) => parts.push(`${fmt.plural(n, `${status} run`)} not plotted`));
            if (missing) parts.push(`${fmt.runs(missing)} without a value for these axes not plotted`);
            // A failed refresh of the chart data keeps the chart drawn from the last data
            // that loaded: say how old it is (not when only the table page failed).
            const failedRefresh = this.state === 'error' && this._plotLoadFailed && !!this._plotLoadedAt;
            if (failedRefresh) {
                parts.push(`chart data from ${fmt.time(new Date(this._plotLoadedAt))}: the refresh failed`
                    + `${this.loadError && this.loadError.message ? ` (${this.loadError.message})` : ''}`);
            }
            this._noteFailed = failedRefresh;
            note.textContent = parts.join(' \u00b7 ');
        }

        if (!plotEl) return;
        // Without Plotly no chart can be drawn, now or once runs arrive: say so first.
        if (!this.chartsAvailable(plotEl)) {
            this.chartGone();
            return;
        }
        if (!points.length) {
            ResultsUI.plotMessage(plotEl, this.emptyPlotMessage({ failed, pending, other, xt: this.axisTitle(x), yt: this.axisTitle(y) }));
            this.chartGone();
            return;
        }
        // A previous empty-state message is not part of the graph. Plotly.purge
        // keeps the js-plotly-plot class, so the message itself is the signal:
        // whenever one is there, start from an empty element.
        const stale = plotEl.querySelectorAll(':scope > .plot-empty');
        if (stale.length || !plotEl.classList.contains('js-plotly-plot')) {
            if (typeof Plotly !== 'undefined' && plotEl.data) Plotly.purge(plotEl);
            plotEl.innerHTML = '';
            delete plotEl.dataset.clickBound;
        }

        const xt = this.axisTitle(x);
        const yt = this.axisTitle(y);
        const ct = colorKey ? metricCatalog.axisLabel(colorKey) : '';
        const T = ResultsUI.plotText;
        const hover = (p) => {
            const lines = [
                `<b>Run #${Number(p.run.id)}</b> ${T(p.run.strategy_id)}`,
                `${T(xt)}: ${T(this.axisDisplay(x, p.x))}`,
                `${T(yt)}: ${T(this.axisDisplay(y, p.y))}`,
            ];
            if (colorKey) lines.push(`${T(ct)}: ${T(metricCatalog.format(colorKey, p.c))}`);
            if (server && server.ranks[String(p.run.id)] !== undefined) {
                // 0-based ranks: 0 is the front, 1 the front once it is removed, ...
                const rank = server.ranks[String(p.run.id)];
                let line = rank === 0 ? 'On the Pareto front'
                    : `Behind the Pareto front (layer ${rank + 1}: ${rank} better layer${rank === 1 ? '' : 's'})`;
                if (rank === 0 && String(p.run.id) in server.crowding && server.crowding[String(p.run.id)] === null) {
                    line += ' (an end point: best on one objective)';
                }
                lines.push(line);
            }
            if (this.selected.has(p.run.id)) lines.push('(selected for comparison)');
            return lines.join('<br>');
        };
        const px = (p) => ResultsUI.plotValue(x, p.x);
        const py = (p) => ResultsUI.plotValue(y, p.y);
        const traceOf = (pts, extra) => Object.assign({
            type: 'scatter',
            mode: 'markers',
            x: pts.map(px),
            y: pts.map(py),
            customdata: pts.map(p => p.run.id),
            text: pts.map(hover),
            hovertemplate: '%{text}<extra></extra>',
        }, extra);

        const traces = [];
        const colored = colorKey ? points.filter(p => p.c !== null) : [];
        const plain = colorKey ? points.filter(p => p.c === null) : points;
        let scale = null;
        if (colored.length) {
            // Coloured like the axes show the metric: drawdowns as losses (negative).
            const cAxis = { kind: 'metric', key: colorKey };
            const values = colored.map(p => ResultsUI.plotValue(cAxis, p.c));
            scale = ResultsUI.colourScale(values, ResultsUI.colourDirection(colorKey));
            traces.push(traceOf(colored, {
                name: 'Runs',
                marker: {
                    size: 9,
                    color: values,
                    // A robust range (clipped values take the end colours; the hover
                    // keeps the true value). No cmid: it applies only with cauto and
                    // would make the range symmetric again.
                    colorscale: scale.colorscale,
                    cmin: scale.cmin,
                    cmax: scale.cmax,
                    cauto: false,
                    // All values equal: one colour, and a bar around them would be made up.
                    showscale: !scale.uniform,
                    colorbar: Object.assign({
                        title: { text: T(this.axisTitle(cAxis)), side: 'right', font: { color: '#b4bfcc' } },
                        tickfont: { color: '#8b96a5' },
                        outlinewidth: 0,
                    }, ResultsUI.axisTicks(cAxis)),
                    line: { width: colored.map(p => (this.selected.has(p.run.id) ? 2 : 0)), color: '#ffffff' },
                },
            }));
        }
        if (plain.length) {
            const selected = p => this.selected.has(p.run.id);
            traces.push(traceOf(plain, {
                name: colorKey ? `No ${T(ct)} value` : 'Runs',
                marker: colorKey ? {
                    // Hollow: a run without a value, never confused with a value
                    // near 0 (the colour scale's grey midpoint). Selected: white.
                    size: 9,
                    symbol: 'circle-open',
                    color: plain.map(p => (selected(p) ? '#ffffff' : ResultsUI.COLOURS.missing)),
                    line: { width: plain.map(p => (selected(p) ? 2 : 1.5)) },
                } : {
                    size: 9,
                    color: '#4fa3ff',
                    line: { width: plain.map(p => (selected(p) ? 2 : 0)), color: '#ffffff' },
                },
            }));
        }
        this.renderColourNote(colorKey, scale);
        if (staircase.length > 1) {
            traces.push({
                type: 'scatter',
                mode: 'lines',
                x: staircase.map(px),
                y: staircase.map(py),
                line: { shape: 'hv', color: '#f0b429', width: 2, dash: 'dot' },
                hoverinfo: 'skip',
                name: 'Front boundary',
                showlegend: false,
            });
        }
        if (front.length) {
            traces.push(traceOf(front, {
                name: `Pareto front (${front.length})`,
                marker: { size: 15, symbol: 'diamond-open', color: '#f0b429', line: { width: 2.5, color: '#f0b429' } },
            }));
        }
        this._plotRunIds = points.map(p => p.run.id);

        const layout = ResultsUI.darkLayout({
            title: { text: T(`${yt} vs ${xt}`), font: { size: 13, color: '#e6ebf2' }, x: 0.01, xanchor: 'left' },
            xaxis: Object.assign({ title: { text: T(xt) }, type: categorical.x ? 'category' : '-' }, ResultsUI.axisTicks(x)),
            yaxis: Object.assign({ title: { text: T(yt) }, type: categorical.y ? 'category' : '-' }, ResultsUI.axisTicks(y)),
            height: 500,
            showlegend: traces.length > 1,
            // Zoom / pan survive the automatic refreshes while a sweep runs;
            // they reset only when the axes or the filters change.
            uirevision: JSON.stringify([xSel.value, ySel.value, categorical, this.filters]),
        });

        const drawn = ResultsUI.draw(plotEl, traces, layout, () => this.chartGone());
        if (!drawn) {
            this.chartGone();
            return;
        }
        drawn.then((ok) => { if (ok) this.updateZoomNote(); });
        if (!plotEl.dataset.clickBound && typeof plotEl.on === 'function') {
            plotEl.dataset.clickBound = '1';
            plotEl.on('plotly_click', (ev) => {
                const pt = ev && ev.points && ev.points[0];
                const runId = pt && Number(pt.customdata);
                if (!Number.isInteger(runId)) return;
                if (ev.event && ev.event.shiftKey) this.toggleSelected(runId, !this.selected.has(runId));
                else this.viewRun(runId);
            });
            // A zoom survives the automatic refreshes (uirevision): say when it is on.
            plotEl.on('plotly_relayout', () => this.updateZoomNote());
        }
    }

    /** The correlator shows no chart (a message instead): its notes about the chart go too. */
    chartGone() {
        const plotEl = document.getElementById('correlatorPlot');
        if (plotEl) delete plotEl.dataset.clickBound;
        this._plotRunIds = [];
        this.renderColourNote('', null);
        this.updateZoomNote();
    }

    /**
     * Why nothing is plotted, in words that point at what would help: no
     * runs at all, only failed / unfinished runs (the Status filter), or no
     * values for the chosen axes.
     */
    emptyPlotMessage({ failed = 0, pending = 0, other = {}, xt = '', yt = '' } = {}) {
        const filtered = Object.values(this.filters).some(v => v !== '');
        const runs = this.plotRuns || [];
        if (!runs.length) return filtered ? 'No runs match these filters.' : 'No runs to plot yet.';
        const completed = runs.filter(r => r && (!r.status || r.status === 'completed')).length;
        if (!completed) {
            const bits = [];
            if (failed) bits.push(`${fmt.count(failed)} failed`);
            if (pending) bits.push(`${fmt.count(pending)} ${pending === 1 ? 'is' : 'are'} still in progress`);
            Object.entries(other).forEach(([status, n]) => bits.push(`${fmt.count(n)} ${status}`));
            let text = `No completed runs to plot: of the ${fmt.runs(runs.length)}${filtered ? ' matching these filters' : ''}, `
                + `${bits.join(', ') || 'none has completed'}. Only completed runs have metrics.`;
            if (this.filters.status && this.filters.status !== 'completed') {
                text += ' Set Status to "Any status" or "Completed" to plot completed runs.';
            }
            return text;
        }
        return `No completed run has a value for both ${xt || 'axes'} and ${yt || 'the other axis'}. `
            + `Pick other axes${filtered ? ' or filters' : ''}.`;
    }

    /**
     * Chart area while the first dataset (or one for new filters) loads: a
     * "Loading" line instead of an empty box. A drawn chart stays until the
     * new data arrive; a message for the same filters stays too (no flicker on
     * automatic refreshes).
     */
    renderPlotLoading(plotKey) {
        const plotEl = document.getElementById('correlatorPlot');
        if (!plotEl || !this.chartsAvailable(plotEl)) return;
        if (ResultsUI.chartDrawn(plotEl)) return;
        const shown = plotEl.querySelector(':scope > .plot-empty');
        if (shown && plotKey === this._plotKey && !shown.classList.contains('plot-error')) return;
        if (shown && shown.classList.contains('plot-loading')) return;  // already says so
        this.showPlotLoading(plotEl);
        this.chartGone();
    }

    /** No dataset for the current filters has been applied yet (the first load, new filters). */
    plotPending() {
        return this._plotKey !== JSON.stringify(this.queryFilters());
    }

    /**
     * The chart area while no dataset for the current filters has been
     * applied: Loading, or the failed load's message with its Retry (and the
     * time left until the automatic retry).
     */
    renderPlotPending(plotEl) {
        if (this.state === 'error') {
            if (!plotEl.querySelector(':scope > .plot-error button[data-action=retry-runs]')) {
                this.showPlotError(plotEl, this.loadError, this.retryLeftMs());
            }
        } else if (!plotEl.querySelector(':scope > .plot-loading')) {
            this.showPlotLoading(plotEl);
        }
        this.chartGone();
    }

    /**
     * "Loading runs for the chart…" in ``plotEl``. After SLOW_LOAD_S of
     * waiting it adds how long (a stalled or very slow backend), so a long
     * wait does not read as a page that stopped.
     */
    showPlotLoading(plotEl) {
        const base = 'Loading runs for the chart\u2026';
        const p = ResultsUI.plotMessage(plotEl, base, 'plot-loading');
        const tick = setInterval(() => {
            if (!p.isConnected) {
                clearInterval(tick);
                return;
            }
            const waited = this._plotWaitSince ? Math.floor((Date.now() - this._plotWaitSince) / 1000) : 0;
            const text = waited >= ResultsUI.SLOW_LOAD_S ? `${base} Still waiting for the backend (${waited} s).` : base;
            if (p.textContent !== text) p.textContent = text;
        }, 1000);
        return p;
    }

    /**
     * A failed load: a drawn chart is kept (its note says the data are old);
     * an empty chart area says why and offers Retry (and when it retries by
     * itself), instead of staying an empty box.
     */
    renderPlotError(error, retryMs = 0) {
        const plotEl = document.getElementById('correlatorPlot');
        if (!plotEl || !this.chartsAvailable(plotEl)) return;
        if (ResultsUI.chartDrawn(plotEl)) {
            this.updateCorrelator();
            return;
        }
        this.showPlotError(plotEl, error, retryMs);
        this.chartGone();
    }

    /** The failed load's message in ``plotEl``, with Retry (and when it retries by itself). */
    showPlotError(plotEl, error, retryMs = 0) {
        const why = error && error.message ? error.message : 'the backend did not answer';
        const retry = ResultsUI.el('button', 'btn btn-sm', 'Retry');
        retry.type = 'button';
        retry.dataset.action = 'retry-runs';
        const left = retryMs ? ` Retrying in ${Math.max(1, Math.round(retryMs / 1000))} s.` : '';
        ResultsUI.plotMessage(plotEl, `Could not load the runs for the chart: ${why}.${left}`, 'plot-error', retry);
    }

    /** "Zoomed in: N of M runs in view" with Reset zoom, while the correlator is zoomed. */
    updateZoomNote() {
        const box = document.getElementById('correlatorZoomNote');
        const text = document.getElementById('correlatorZoomText');
        if (!box || !text) return;
        const gd = document.getElementById('correlatorPlot');
        const fl = gd && ResultsUI.chartDrawn(gd) ? gd._fullLayout : null;
        const xa = fl && fl.xaxis;
        const ya = fl && fl.yaxis;
        if (!xa || !ya || (xa.autorange !== false && ya.autorange !== false)) {
            box.hidden = true;
            return;
        }
        const inside = (ax, v) => {
            if (ax.autorange !== false || !Array.isArray(ax.range)) return true;
            const [a, b] = ax.range.map(r => ax.r2l(r));
            const l = ax.d2l(v);
            return Number.isFinite(l) && l >= Math.min(a, b) && l <= Math.max(a, b);
        };
        let total = 0;
        let shown = 0;
        (gd.data || []).forEach((t) => {
            if (t.mode !== 'markers' || String(t.name || '').startsWith('Pareto front')) return;
            (t.x || []).forEach((xv, i) => {
                total += 1;
                if (inside(xa, xv) && inside(ya, t.y[i])) shown += 1;
            });
        });
        text.textContent = shown
            ? `Zoomed in: ${fmt.count(shown)} of ${fmt.runs(total)} in view.`
            : `Zoomed in: none of the ${fmt.runs(total)} plotted is inside this view.`;
        box.hidden = false;
    }

    resetZoom() {
        const gd = document.getElementById('correlatorPlot');
        if (typeof Plotly === 'undefined' || !gd || !ResultsUI.chartDrawn(gd)) return;
        Plotly.relayout(gd, { 'xaxis.autorange': true, 'yaxis.autorange': true })
            .then(() => this.updateZoomNote(), () => {});
    }

    /** The one-line note on how the colour range maps the values (only when it clips). */
    renderColourNote(colorKey, scale) {
        const el = document.getElementById('correlatorColourNote');
        if (!el) return;
        const text = colorKey && scale ? ResultsUI.colourNoteText(colorKey, scale) : '';
        el.textContent = text;
        el.hidden = !text;
    }

    // ------------------------------------------------------------------
    // Colour scale of the correlator's "Color by" metric
    // ------------------------------------------------------------------

    /**
     * Colours on the #0e1218 plot background. Amber (#f0b429) is the Pareto
     * front's: no continuous scale uses yellow or amber.
     *
     * Diverging (signed values, 0 at the neutral stop): loss red, a mid grey
     * that is still visible (4.3:1), and a teal green. Not the plain green
     * #3ddc84: for deuteranopes #ff5c5c and #3ddc84 both look olive yellow
     * (CIEDE76 16, about as close to each other as to the amber front).
     * #2dd4bf stays green for most viewers and reads blue-grey to
     * deuteranopes: 46 from the red end (32 for protanopes), and 92 from the
     * amber front (77 for deuteranopes, 71 for protanopes); the red end is 66
     * from amber. The grey midpoint is the darkest stop, so both ends stand
     * out. (Machado 2009 simulation, CIELAB dE76.) For protanopes the red end
     * and the grey have about the same lightness (L* 53 and 51) but stay 30
     * apart in hue; a lighter red would bring the two ends closer together
     * (dE 32 down to 24-27), so the red stays.
     *
     * Sequential (unsigned values): blue to pale cyan, lightness rising
     * monotonically (L* 49 to 92); the low end is 4.0:1 on the background.
     */
    static COLOURS = {
        bad: '#ff5c5c',
        neutral: '#6f7a89',
        good: '#2dd4bf',
        sequential: ['#4a6fd1', '#4fa3ff', '#b5f1ff'],
        missing: '#8b96a5',
    };

    /** Percentile ``p`` (0..1) of ascending ``sorted`` values, linearly interpolated. */
    static percentile(sorted, p) {
        if (!sorted.length) return null;
        const k = (sorted.length - 1) * p;
        const lo = Math.floor(k);
        const hi = Math.ceil(k);
        return sorted[lo] + (sorted[hi] - sorted[lo]) * (k - lo);
    }

    /** The colour ``t`` (0..1) of the way from hex colour ``a`` to ``b`` (as Plotly interpolates: RGB). */
    static mixColour(a, b, t) {
        const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
        const [x, y] = [rgb(a), rgb(b)];
        return `#${x.map((v, i) => Math.round(v + (y[i] - v) * t).toString(16).padStart(2, '0')).join('')}`;
    }

    /** "Better" of a colour metric as plotted: drawdowns are drawn as losses, so nearer 0 is better. */
    static colourDirection(key) {
        const dir = metricCatalog.direction(key) === 'minimize' ? 'minimize' : 'maximize';
        if (!ResultsUI.DRAWDOWN_METRICS.includes(key)) return dir;
        return dir === 'minimize' ? 'maximize' : 'minimize';
    }

    /**
     * Colour range and scale of ``values`` (plotted values, nulls removed).
     *
     * Range: the 5th..95th percentile with 10 or more values (min..max when
     * those two are equal: most values the same, a few not), else min..max.
     * Values outside take the end colours (Plotly clamps them). When every
     * value is equal (all 0 included) the scale is ``uniform``: one colour,
     * no colour bar; the small range around the value only gives Plotly a
     * span (it is never shown as if it were data).
     *
     * Values on both sides of 0 (in the data, not in a widened range) are
     * signed: diverging, with the neutral stop
     * exactly at 0 (asymmetric stops, so the short side keeps its full
     * colour ramp). A side too small to reach past the 5% tail (a couple of
     * losers among winners) ends at its own extreme instead, so a loss is
     * never drawn in a winner's colour. Each side's median value is drawn at
     * least halfway along its ramp (an extra stop where a linear ramp would
     * put it nearer the grey): extreme values stretch a side's range, and the
     * typical losing run would otherwise be drawn in the neutral grey.
     *
     * Otherwise sequential, brighter = better. ``direction`` "minimize" turns
     * either scale round (green / bright = low).
     */
    static colourScale(values, direction = 'maximize') {
        const v = values.filter(Number.isFinite).sort((a, b) => a - b);
        if (!v.length) return null;
        const C = ResultsUI.COLOURS;
        const min = v[0];
        const max = v[v.length - 1];
        let robust = v.length >= 10;
        let cmin = robust ? ResultsUI.percentile(v, 0.05) : min;
        let cmax = robust ? ResultsUI.percentile(v, 0.95) : max;
        if (robust && !(cmax > cmin)) {
            // The middle 90% are all one value but the rest are not: the full range
            // (a made-up range around that value would clip real ones).
            robust = false;
            cmin = min;
            cmax = max;
        }
        const signed = min < 0 && max > 0;
        const widened = { low: signed && !(cmin < 0), high: signed && !(cmax > 0) };
        if (widened.low) cmin = min;
        if (widened.high) cmax = max;
        const uniform = !(max > min);
        if (uniform) {
            const half = Math.abs(min) * 0.05 || 1;
            cmin = min - half;
            cmax = min + half;
        }
        const below = v.filter(x => x < cmin).length;
        const above = v.filter(x => x > cmax).length;
        const minimize = direction === 'minimize';
        const at = x => (x - cmin) / (cmax - cmin);
        let colorscale;
        let neutral = null;
        const medians = { low: null, high: null };
        if (signed) {
            neutral = at(0);
            const lowEnd = minimize ? C.good : C.bad;
            const highEnd = minimize ? C.bad : C.good;
            const side = list => (list.length ? ResultsUI.percentile(list, 0.5) : null);
            medians.low = side(v.filter(x => x < 0));
            medians.high = side(v.filter(x => x > 0));
            const EPS = 1e-6;
            // Only where it strengthens the colour: nearer 0 than half the side's end.
            const weak = (m, end) => m !== null && Math.abs(m) < Math.abs(end) / 2;
            colorscale = [[0, lowEnd]];
            if (weak(medians.low, cmin) && at(medians.low) > EPS && at(medians.low) < neutral - EPS) {
                colorscale.push([at(medians.low), ResultsUI.mixColour(C.neutral, lowEnd, 0.5)]);
            }
            colorscale.push([neutral, C.neutral]);
            if (weak(medians.high, cmax) && at(medians.high) > neutral + EPS && at(medians.high) < 1 - EPS) {
                colorscale.push([at(medians.high), ResultsUI.mixColour(C.neutral, highEnd, 0.5)]);
            }
            colorscale.push([1, highEnd]);
        } else {
            const ramp = minimize ? C.sequential.slice().reverse() : C.sequential;
            colorscale = ramp.map((c, i) => [i / (ramp.length - 1), c]);
        }
        return {
            cmin, cmax, colorscale, neutral, signed, uniform, medians,
            min, max, count: v.length, robust, widened, below, above, clipped: below + above,
        };
    }

    /** A colour-range value in a few characters ("-18.4", "-$20,273", "93.0%", "1,000,000"). */
    static colourValueText(key, value) {
        const unit = metricCatalog.unit(key);
        if (unit === 'usd') return fmt.usd(value, 0);
        if (unit === 'percent') return fmt.pct(value, 1);
        if (unit === 'count') return fmt.count(value);
        if (unit === 'minutes') return fmt.minutes(value);
        return Math.abs(value) >= 100 ? fmt.count(value) : String(Number(value.toPrecision(3)));
    }

    /**
     * The colour note: when the range clips, what it is, how many runs lie
     * beyond it and the full range; when every value is equal, that value
     * (there is no colour bar then).
     */
    static colourNoteText(key, scale) {
        if (!scale) return '';
        const t = v => ResultsUI.colourValueText(key, v);
        if (scale.uniform) {
            // Drawdowns are drawn as losses, but without a colour bar the size reads best.
            const value = t(ResultsUI.DRAWDOWN_METRICS.includes(key) ? Math.abs(scale.min) : scale.min);
            const label = metricCatalog.label(key);
            return scale.count === 1
                ? `${label} is ${value} for the one run that has it (no colour bar).`
                : `${label} is ${value} for all ${fmt.runs(scale.count)} that have it, so they share one colour (no colour bar).`;
        }
        if (!scale.clipped) return '';
        const n = scale.clipped;
        const percentiles = scale.robust && !scale.widened.low && !scale.widened.high;
        const range = `${t(scale.cmin)} to ${t(scale.cmax)}`;
        return `Colour range clipped to ${percentiles ? `the middle 90% of runs (${range})` : range}; `
            + `${fmt.runs(n)} beyond it ${n === 1 ? 'uses' : 'use'} the end colours `
            + `(full range ${t(scale.min)} to ${t(scale.max)}).`;
    }

    // ------------------------------------------------------------------
    // Drawing (every chart of the page)
    // ------------------------------------------------------------------

    /** A chart is drawn in ``el`` (not a message, not purged). */
    static chartDrawn(el) {
        return !!(el && el.data && el._fullLayout && !el.querySelector(':scope > .plot-empty'));
    }

    /** Replace a chart (or anything else) in ``el`` by a message, plus an optional button. */
    static plotMessage(el, text, extraClass = '', button = null) {
        if (typeof Plotly !== 'undefined' && el.data) Plotly.purge(el);
        delete el.dataset.clickBound;
        el.innerHTML = '';
        const p = ResultsUI.el('p', `plot-empty${extraClass ? ` ${extraClass}` : ''}`, text);
        if (button) p.append(' ', button);
        el.appendChild(p);
        return p;
    }

    /**
     * Plotly.react that never leaves a blank box: an exception (or a rejected
     * draw) puts a message in the chart area instead, and the chart follows
     * its box's size from then on. Returns null when Plotly threw, else a
     * promise of true (drawn) or false (the draw failed); it never rejects.
     * ``onFail`` runs after a failure was shown.
     */
    static draw(el, traces, layout, onFail = null) {
        const fail = (error) => {
            console.error('Chart could not be drawn:', error);
            ResultsUI.plotMessage(el, `The chart could not be drawn: ${error && error.message ? error.message : error}.`, 'plot-error');
            if (onFail) onFail(error);
            return false;
        };
        let done;
        try {
            // As wide as the box is now. A hidden box (0 px) leaves the width
            // to Plotly (700 px, or the chart's current width); watchSize fits
            // it once the box is shown.
            const width = ResultsUI.boxWidth(el);
            const sized = width && layout.width === undefined ? Object.assign({}, layout, { width }) : layout;
            done = Promise.resolve(Plotly.react(el, traces, sized, ResultsUI.plotConfig()));
        } catch (error) {
            fail(error);
            return null;
        }
        ResultsUI.watchSize(el);
        return done.then(() => true, fail);
    }

    /** Width a chart in ``el`` should have: its content box; 0 while it is not displayed. */
    static boxWidth(el) {
        if (!el || !el.isConnected || !el.getClientRects().length) return 0;
        const style = getComputedStyle(el);
        const width = el.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0);
        return width > 0 ? Math.floor(width) : 0;
    }

    /**
     * Charts follow their box's width: a chart drawn while its panel was
     * hidden (logged out when the page loaded: Plotly's 700 px default),
     * while a modal had hidden the page scrollbar, or before a window resize
     * would otherwise keep the wrong width. One ResizeObserver fits every
     * drawn chart whose box changed (in the next frame, so no ResizeObserver
     * loop); without ResizeObserver, window resizes do.
     */
    static watchSize(el) {
        if (!el || el._sizeWatched) return;
        if (!ResultsUI._sizeWatch) {
            const pending = new Set();
            const watched = new Set();
            let frame = 0;
            const flush = () => {
                frame = 0;
                const targets = [...pending];
                pending.clear();
                targets.forEach((target) => {
                    if (!target.isConnected) {
                        if (ResultsUI._sizeWatch.observer) ResultsUI._sizeWatch.observer.unobserve(target);
                        watched.delete(target);
                        target._sizeWatched = false;
                    } else {
                        ResultsUI.fitWidth(target);
                    }
                });
            };
            const later = (targets) => {
                targets.forEach(t => pending.add(t));
                if (!frame) frame = requestAnimationFrame(flush);
            };
            const observer = typeof ResizeObserver === 'undefined' ? null
                : new ResizeObserver(entries => later(entries.map(e => e.target)));
            if (!observer) window.addEventListener('resize', () => later([...watched]));
            ResultsUI._sizeWatch = { observer, watched };
        }
        el._sizeWatched = true;
        ResultsUI._sizeWatch.watched.add(el);
        if (ResultsUI._sizeWatch.observer) ResultsUI._sizeWatch.observer.observe(el);
    }

    /**
     * Give a drawn chart whose box is displayed and no longer as wide as the
     * chart the box's width. Only the width changes (relayout): the layout's
     * height stays, and a zoom too.
     */
    static fitWidth(el) {
        if (typeof Plotly === 'undefined' || !ResultsUI.chartDrawn(el)) return;
        const width = ResultsUI.boxWidth(el);
        if (!width || Math.abs((el._fullLayout.width || 0) - width) < 1) return;
        try {
            Promise.resolve(Plotly.relayout(el, { width })).catch(() => {});
        } catch (error) {
            // purged meanwhile: the next draw sizes it
        }
    }

    /** Stop following ``el``'s size (the observer would keep a removed chart alive). */
    static unwatchSize(el) {
        const watch = ResultsUI._sizeWatch;
        if (!el || !watch || !el._sizeWatched) return;
        if (watch.observer) watch.observer.unobserve(el);
        watch.watched.delete(el);
        el._sizeWatched = false;
    }

    /**
     * Release the charts in ``root`` before it is emptied or refilled (the run
     * detail and compare dialogs): Plotly's graph data, SVG and listeners, and
     * the size watch. Otherwise every dialog opened kept its charts alive (about
     * 0.75 MB and 1,200 DOM nodes per run detail with a 1,000-session curve).
     */
    static releaseCharts(root) {
        if (!root) return;
        const charts = new Set(root.querySelectorAll('.js-plotly-plot'));
        if (ResultsUI._sizeWatch) ResultsUI._sizeWatch.watched.forEach((el) => { if (root.contains(el)) charts.add(el); });
        charts.forEach((el) => {
            if (typeof Plotly !== 'undefined' && (el.data || el._fullLayout)) {
                try {
                    Plotly.purge(el);
                } catch (error) {
                    // half-drawn: nothing more to free
                }
            }
            ResultsUI.unwatchSize(el);
        });
    }

    /** No Plotly (the vendored file did not load): the message every chart area shows. */
    static NO_PLOTLY = 'Charts are unavailable: the Plotly charting library '
        + '(/static/vendor/plotly-2.27.0.min.js) did not load from the backtester. Reload the page; '
        + 'if this keeps happening, check that frontend/vendor/plotly-2.27.0.min.js is present on the server.';

    /**
     * Plotly is served with the page (frontend/vendor). If it did not load,
     * say so in the chart area instead of failing with a ReferenceError or
     * leaving the box blank.
     */
    chartsAvailable(container) {
        if (typeof Plotly !== 'undefined') return true;
        const el = typeof container === 'string' ? document.getElementById(container) : container;
        if (el && !el.querySelector(':scope > .plot-unavailable')) {
            el.innerHTML = '';
            el.appendChild(ResultsUI.el('p', 'plot-empty plot-unavailable', ResultsUI.NO_PLOTLY));
        }
        return false;
    }

    // ------------------------------------------------------------------
    // Run detail
    // ------------------------------------------------------------------

    /**
     * Per-session cumulative P&L from the stored equity curve, including the
     * first session, plus account equity when the starting capital is known.
     * Point fields (backend/models.py EquityPoint): {date, pnl, cum_pnl,
     * equity, num_filled}, day 1 included. cum_pnl is used when every point
     * has it, else equity minus the starting capital, else the summed pnl,
     * else (rows stored before that format) the platform nlv.
     */
    static equitySeries(run) {
        const curve = Array.isArray(run.equity_curve) ? run.equity_curve.filter(d => d && typeof d === 'object') : [];
        if (!curve.length) return null;
        const n = fmt.num;
        const total = n(run.total_pnl);
        let start = n(run.starting_capital);
        const notes = [];
        let cum;

        const all = (fn) => curve.every(d => fn(d) !== null);
        if (all(d => n(d.cum_pnl))) {
            cum = curve.map(d => n(d.cum_pnl));
        } else if (all(d => n(d.equity)) && (start !== null || n(curve[0].pnl) !== null)) {
            if (start === null) start = n(curve[0].equity) - n(curve[0].pnl);
            cum = curve.map(d => n(d.equity) - start);
        } else if (curve.some(d => n(d.pnl) !== null)) {
            let c = 0;
            let gaps = 0;
            cum = curve.map((d) => {
                const v = n(d.pnl);
                if (v === null) gaps += 1;
                c += v === null ? 0 : v;
                return c;
            });
            if (gaps) notes.push(`${fmt.plural(gaps, 'session')} ${gaps === 1 ? 'has' : 'have'} no P&L value and add${gaps === 1 ? 's' : ''} nothing to the curve.`);
        } else if (all(d => n(d.nlv))) {
            // Rows stored before the EquityPoint format carry only the platform's
            // account value (nlv). Its start is the stored starting capital, or
            // the last value minus the run's Total P&L.
            const last = n(curve[curve.length - 1].nlv);
            if (start === null && total !== null) start = last - total;
            if (start === null) {
                start = n(curve[0].nlv);
                notes.push('No starting capital is stored, so the curve is measured from the first session\'s account value (that session\'s P&L is not shown).');
            }
            cum = curve.map(d => n(d.nlv) - start);
            notes.push('Older run: the curve is built from the platform\'s account value (nlv).');
        } else {
            return null;
        }
        if (start === null && all(d => n(d.equity))) start = n(curve[0].equity) - cum[0];
        const fills = curve.map(d => n(d.num_filled));
        const unfilled = fills.filter(f => f === 0).length;
        if (fills.every(f => f !== null) && unfilled) {
            notes.push(`${unfilled} of ${fmt.plural(curve.length, 'session')} filled no order.`);
        }

        const dates = curve.map((d, i) => (d.date ? String(d.date).slice(0, 10) : `#${i + 1}`));
        const isDate = dates.every(d => /^\d{4}-\d{2}-\d{2}$/.test(d));
        // A starting point before the first session, so the first session's
        // P&L is drawn as a move away from the starting capital.
        let origin = 'Start';
        if (isDate) {
            const first = new Date(`${dates[0]}T00:00:00Z`);
            first.setUTCDate(first.getUTCDate() - 1);
            origin = first.toISOString().slice(0, 10);
        }
        const x = [origin].concat(dates);
        const cumWithOrigin = [0].concat(cum);
        const last = cum[cum.length - 1];
        if (total !== null && Math.abs(last - total) > 0.01) {
            notes.push(`The curve ends at ${fmt.usd(last)}, but the run's Total P&L is ${fmt.usd(total)}.`);
        }
        // Daily P&L (for seasonality when the run has none stored).
        const daily = curve.map((d, i) => {
            const v = n(d.pnl);
            return { date: dates[i], pnl: v !== null ? v : (cum[i] - (i ? cum[i - 1] : 0)) };
        });
        return {
            x,
            cum: cumWithOrigin,
            equity: start !== null ? cumWithOrigin.map(v => start + v) : null,
            start,
            isDate,
            notes,
            daily,
            // Per point (the origin has none): that session's P&L and fills, for the hover.
            pnl: [null].concat(daily.map(d => d.pnl)),
            fills: [null].concat(fills),
        };
    }

    async viewRun(runId) {
        let run;
        try {
            run = await api.getRun(runId);
        } catch (error) {
            alertModal.show('Load Run Details Failed', error.status === 404
                ? `Run #${runId} no longer exists (it may have been deleted). The list has been refreshed.`
                : error.message);
            if (error.status === 404) this.loadRuns();
            return;
        }
        const modal = document.getElementById('runDetailModal');
        const content = document.getElementById('runDetailContent');
        // The strategy's name leads; its ID stays in the line below the title.
        const title = document.getElementById('runDetailTitle');
        const name = ResultsUI.strategyName(run.strategy_id);
        title.textContent = `Run #${Number(run.id)} \u2014 ${name || run.strategy_id || ''}`;
        title.title = run.strategy_id ? `Strategy ID ${run.strategy_id}` : '';
        ResultsUI.releaseCharts(content);  // the previous run's charts
        content.innerHTML = '';
        content.appendChild(this.buildRunDetail(run));
        modalManager.open(modal, { initialFocus: '#closeRunDetailModal' });

        const series = ResultsUI.equitySeries(run);
        this.drawRunEquityChart('runEquityPlot', run, series, 'cum');
        const modeSel = document.getElementById('runEquityMode');
        if (modeSel) modeSel.addEventListener('change', () => this.drawRunEquityChart('runEquityPlot', run, series, modeSel.value));
        this.drawSeasonality(run, series);
    }

    /** Library name of a run's strategy_id, or null when it is not in the library. */
    static strategyName(strategyId) {
        if (!strategyId || typeof strategyUI === 'undefined' || !Array.isArray(strategyUI.strategies)) return null;
        const s = strategyUI.strategies.find(x => x.strategy_id === strategyId);
        return s && s.name && s.name !== strategyId ? s.name : null;
    }

    /**
     * Plain-language wording of the backend's run warnings (metrics.py). An
     * unknown warning is shown as sent.
     */
    static RUN_WARNING_TEXT = [
        [/^starting_capital not reported by the platform; derived as ending NLV minus the sum of session P&L\.?$/,
            'The platform did not report the starting capital. It is taken as the final account value minus the summed session P&L.'],
        [/^starting_capital not reported by the platform; derived from ending NLV and total return\.?$/,
            'The platform did not report the starting capital. It is worked out from the final account value and the total return.'],
        [/^starting_capital unknown; assumed \$100,000 for percentage and ratio metrics\.?$/,
            'The starting capital is unknown, so percentages and ratios assume $100,000.'],
    ];

    static runWarningText(text) {
        const raw = String(text);
        const hit = ResultsUI.RUN_WARNING_TEXT.find(([re]) => re.test(raw));
        return hit ? hit[1] : raw;
    }

    /**
     * A runs-import error as a person reads it: the backend counts rows from
     * 0 and prints a missing value as Python's None.
     */
    static importErrorText(text) {
        return String(text)
            .replace(/^row (\d+):/, (_, n) => `Row ${Number(n) + 1}:`)
            .replace(/,? got None\b/g, ' (it is missing)')
            .replace(/\bgot '([^']*)'/g, "got \"$1\"");
    }

    /** Small DOM helper: element with class and text. */
    static el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    metricRows(run) {
        const basis = run.stats_basis === 'session';
        const unitWord = basis ? 'sessions' : 'trades';
        const L = (key, fallback) => (metricCatalog.has(key) ? metricCatalog.label(key) : fallback);
        return [
            ['Returns', [
                ['Total P&L', fmt.usd(run.total_pnl)],
                ['Net P&L', fmt.usd(run.net_pnl)],
                ['Gross P&L', fmt.usd(run.gross_pnl)],
                ['Fees & commissions', fmt.usd(run.total_commissions)],
                ['Starting capital', fmt.usd(run.starting_capital)],
                ['Final equity', fmt.usd(run.final_equity)],
                ['Total return', fmt.pct(run.total_return_pct)],
                ['CAGR', fmt.pct(run.cagr_pct)],
            ]],
            ['Risk', [
                ['Max drawdown', fmt.drawdown(run.max_drawdown, run.max_drawdown_pct)],
                [L('volatility', 'Volatility'), fmt.pct(run.volatility)],
                ['Sharpe ratio', fmt.fixed(run.sharpe_ratio, 3)],
                ['Sortino ratio', fmt.fixed(run.sortino_ratio, 3)],
                ['Calmar ratio', fmt.fixed(run.calmar_ratio, 3)],
                ['MAR ratio', fmt.fixed(run.mar_ratio, 3)],
                ['Recovery factor', fmt.fixed(run.recovery_factor, 3)],
                ['Best session', fmt.usd(run.best_day)],
                ['Worst session', fmt.usd(run.worst_day)],
            ]],
            [basis ? 'Traded sessions' : 'Trades', [
                [basis ? 'Traded sessions' : 'Trades', fmt.count(run.trade_count)],
                [basis ? 'Winning sessions' : 'Winning trades', fmt.count(run.winning_trades)],
                [basis ? 'Losing sessions' : 'Losing trades', fmt.count(run.losing_trades)],
                [basis ? 'Breakeven sessions' : 'Breakeven trades', fmt.count(run.breakeven_trades)],
                ['Win rate', fmt.pct(run.win_rate)],
                ['Profit factor', fmt.fixed(run.profit_factor, 3)],
                [`Average P&L per ${basis ? 'session' : 'trade'}`, fmt.usd(run.avg_trade_pnl)],
                ['Expectancy', fmt.usd(run.expectancy)],
                ['Average win', fmt.usd(run.avg_winning_trade)],
                ['Average loss', fmt.usd(run.avg_losing_trade)],
                ['Largest win', fmt.usd(run.largest_win)],
                ['Largest loss', fmt.usd(run.largest_loss)],
                ['Longest win streak', fmt.count(run.consecutive_wins)],
                ['Longest loss streak', fmt.count(run.consecutive_losses)],
                ['Order fills', fmt.count(run.fills_count)],
                ['Backtest sessions', fmt.count(run.session_count)],
                ['Average holding time', fmt.minutes(run.avg_holding_time_minutes)],
                ['Counted as', basis ? 'traded sessions' : (run.stats_basis === 'trade' ? 'individual trades' : `${unitWord} (basis not reported)`), 'text'],
            ]],
        ];
    }

    /** Data-quality notes the UI can see itself (never hides the values). */
    consistencyNotes(run) {
        const notes = [];
        const n = fmt.num;
        const count = n(run.trade_count);
        const w = n(run.winning_trades);
        const l = n(run.losing_trades);
        const b = n(run.breakeven_trades);
        if (count !== null && w !== null && l !== null) {
            const sum = w + l + (b || 0);
            if (sum !== count) {
                const label = run.stats_basis === 'session' ? 'traded sessions' : 'trades';
                notes.push(`Counts disagree: wins + losses${b !== null ? ' + breakeven' : ''} = ${sum}, but ${label} = ${count}.`);
            }
        }
        if (count === 0 && run.status === 'completed') notes.push('This run never filled an order (0 trades): its P&L is not a strategy result.');
        return notes;
    }

    /** A run's window in words for the detail and the comparison: {window, windowTitle, slippage, slippageTitle}. */
    static windowTexts(run) {
        const known = windowFmt.known(run);
        let windowTitle;
        if (known) {
            windowTitle = `Platform sessions ${run.window_from || '?'} to ${run.window_to}`
                + `${run.window_label ? ` (${run.window_label})` : ''}: every backtest covers the platform's full `
                + 'history, which grows by one session each trading day.';
        } else {
            windowTitle = run.status === 'completed'
                ? 'No backtest window is recorded for this run (stored before windows were kept, or imported without the platform answer).'
                : 'A window is recorded only for completed backtests.';
        }
        const slip = run.slippage_setting;
        const hasSlip = slip !== null && slip !== undefined && String(slip).trim() !== '';
        return {
            window: known ? `${windowFmt.text(run)}${run.window_label ? ` \u00b7 ${run.window_label}` : ''}` : fmt.DASH,
            windowTitle,
            slippage: windowFmt.slippage(slip),
            slippageTitle: hasSlip ? `The platform's slippage setting for this backtest (${slip}).`
                : 'No slippage setting is recorded for this run.',
        };
    }

    /**
     * "Backtest window" and "Slippage" of a run (the detail's first rows),
     * with a note when the window ends before the newest one seen.
     */
    runWindowBlock(run) {
        const E = ResultsUI.el;
        const box = E('div', 'run-window');
        const dl = E('dl', 'run-window-rows');
        dl.setAttribute('aria-label', 'Backtest window and slippage');
        const t = ResultsUI.windowTexts(run);
        [['window', 'Backtest window', t.window, t.windowTitle], ['slippage', 'Slippage', t.slippage, t.slippageTitle]]
            .forEach(([key, label, value, title]) => {
                const row = E('div', 'run-window-row');
                row.dataset.row = key;
                const dd = E('dd', value === fmt.DASH ? 'metric-missing' : '', value);
                dd.title = title;
                row.append(E('dt', '', label), dd);
                dl.appendChild(row);
            });
        box.appendChild(dl);
        if (this.windowState(run) === 'older') {
            const ref = this.windowRefFor(run);
            const latest = ref.latest && windowFmt.known(ref.latest) ? windowFmt.text(ref.latest) : windowFmt.date(ref.end);
            box.appendChild(E('p', 'run-window-note', `Ends before the newest window seen (${latest}): this run covers `
                + 'fewer sessions. A sweep reuses it from the cache as it is; tick "Overwrite existing runs" in the '
                + 'Sweep Builder to backtest it again over the newest window.'));
        }
        return box;
    }

    buildRunDetail(run) {
        const E = ResultsUI.el;
        const root = document.createElement('div');
        root.className = 'run-detail';

        const head = E('div', 'run-detail-head');
        const source = run.data_source || 'unknown';
        head.append(
            E('span', `status-badge status-${run.status || ''}`, run.status || ''),
            E('span', `source-badge source-${source}`, source),
        );
        const meta = E('span', 'run-detail-meta');
        const sname = ResultsUI.strategyName(run.strategy_id);
        const bits = [sname ? `Strategy ${sname} (ID ${run.strategy_id})` : `Strategy ${run.strategy_id || fmt.DASH}`];
        if (run.batch_id != null) bits.push(`sweep ${this.sweepLabel(run.batch_id)}`);
        if (run.created_at) bits.push(`created ${fmt.time(run.created_at)}`);
        meta.textContent = bits.join(' \u00b7 ');
        head.appendChild(meta);
        root.appendChild(head);
        root.appendChild(this.runWindowBlock(run));

        if (run.error_message && run.error_message !== 'None') {
            root.appendChild(E('p', 'run-error-detail', `Error: ${ResultsUI.errorWords(run.error_message)}`));
        } else if (run.last_error) {
            root.appendChild(E('p', 'run-warning', `Last failed attempt: ${ResultsUI.errorWords(run.last_error)}`));
        }
        const warnings = (Array.isArray(run.warnings) ? run.warnings : []).map(w => ResultsUI.runWarningText(w))
            .concat(this.consistencyNotes(run));
        if (warnings.length) {
            const ul = E('ul', 'run-warnings');
            ul.setAttribute('aria-label', 'Data quality notes');
            warnings.forEach(w => ul.appendChild(E('li', '', w)));
            root.appendChild(ul);
        }

        const grid = E('div', 'metrics-grid');
        this.metricRows(run).forEach(([title, rows]) => {
            const section = E('section', 'metrics-section');
            section.appendChild(E('h5', '', title));
            const dl = document.createElement('dl');
            rows.forEach(([label, value, kind]) => {
                const row = E('div', kind === 'text' ? 'metric-row metric-row-text' : 'metric-row');
                const cls = value === fmt.DASH ? 'metric-missing' : (kind === 'text' ? 'metric-text' : '');
                const dt = E('dt', '', label);
                const about = ResultsUI.labelDescription(label);
                if (about) dt.title = about;
                row.append(dt, E('dd', cls, value));
                dl.appendChild(row);
            });
            section.appendChild(dl);
            grid.appendChild(section);
        });
        root.appendChild(grid);

        const eqHead = E('div', 'chart-head');
        eqHead.appendChild(E('h5', '', 'P&L / equity curve'));
        const modeLabel = E('label', 'inline-select');
        modeLabel.textContent = 'Show ';
        const modeSel = document.createElement('select');
        modeSel.id = 'runEquityMode';
        modeSel.setAttribute('aria-label', 'Equity curve values');
        [['cum', 'Cumulative P&L ($)'], ['equity', 'Account equity ($)']].forEach(([v, t]) => {
            const o = document.createElement('option');
            o.value = v;
            o.textContent = t;
            modeSel.appendChild(o);
        });
        modeLabel.appendChild(modeSel);
        eqHead.appendChild(modeLabel);
        root.appendChild(eqHead);
        const eqNote = E('p', 'plot-note', '');
        eqNote.id = 'runEquityNote';
        root.appendChild(eqNote);
        const eq = E('div', 'chart-box');
        eq.id = 'runEquityPlot';
        root.appendChild(eq);

        const seasonHead = E('h5', '', 'Seasonality');
        seasonHead.id = 'runSeasonalityHead';
        root.appendChild(seasonHead);
        const season = E('div', 'seasonality-grid');
        season.id = 'runSeasonality';
        root.appendChild(season);

        root.appendChild(E('h5', '', 'Parameters'));
        const params = run.params && typeof run.params === 'object' ? run.params : {};
        // Catalog labels and units as in the builder; the stored key and raw
        // value stay visible (second line / tooltip) for tracing.
        const shown = Object.keys(params).map((k) => {
            const d = typeof strategyUI !== 'undefined' && typeof strategyUI.paramDisplay === 'function'
                ? strategyUI.paramDisplay(k, params[k], params)
                : { label: k, text: typeof params[k] === 'string' ? params[k] : JSON.stringify(params[k]), raw: '' };
            return { key: k, ...d };
        }).sort((a, b) => a.label.localeCompare(b.label) || a.key.localeCompare(b.key));
        if (shown.length) {
            const table = E('table', 'runs-table params-table');
            const tb = document.createElement('tbody');
            shown.forEach((p) => {
                const tr = document.createElement('tr');
                tr.dataset.param = p.key;
                const nameCell = E('td', 'param-name-cell');
                nameCell.appendChild(E('span', 'param-label', p.label));
                if (p.label !== p.key) nameCell.appendChild(E('code', 'param-key', p.key));
                const valueCell = E('td', 'param-value-cell', p.text);
                if (p.raw && p.raw !== p.text) valueCell.title = `Stored value: ${p.raw}`;
                tr.append(nameCell, valueCell);
                tb.appendChild(tr);
            });
            table.appendChild(tb);
            root.appendChild(table);
        } else {
            root.appendChild(E('p', 'empty-note', 'No parameters stored.'));
        }

        if (run.starlark_code) {
            const codeHead = E('div', 'chart-head');
            codeHead.appendChild(E('h5', '', 'Backtested Starlark'));
            const copy = E('button', 'btn btn-sm', 'Copy code');
            copy.type = 'button';
            copy.addEventListener('click', () => {
                const done = () => { copy.textContent = 'Copied!'; setTimeout(() => { copy.textContent = 'Copy code'; }, 1200); };
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(run.starlark_code).then(done, () => { copy.textContent = 'Copy failed'; });
                }
            });
            const dl = E('a', 'btn btn-sm', 'Download .star');
            if (this._codeUrl) URL.revokeObjectURL(this._codeUrl);
            this._codeUrl = URL.createObjectURL(new Blob([run.starlark_code], { type: 'text/plain' }));
            dl.href = this._codeUrl;
            dl.download = `${String(run.strategy_id || 'run').replace(/[^A-Za-z0-9_-]/g, '_')}_run${Number(run.id)}.star`;
            const actions = E('div', 'code-toolbar-actions');
            actions.append(copy, dl);
            codeHead.appendChild(actions);
            root.appendChild(codeHead);
            root.appendChild(E('pre', 'run-starlark', run.starlark_code));
        }
        return root;
    }

    drawRunEquityChart(containerId, run, series = undefined, mode = 'cum') {
        const container = document.getElementById(containerId);
        if (!container) return;
        const s = series === undefined ? ResultsUI.equitySeries(run) : series;
        const note = document.getElementById('runEquityNote');
        const modeSel = document.getElementById('runEquityMode');
        if (!s) {
            // Never fall back to an invented curve: show the absence instead.
            container.innerHTML = '<p class="plot-empty">No per-session equity data was stored for this run. '
                + 'Older runs predate equity capture; re-run the sweep to record it.</p>';
            if (modeSel) modeSel.disabled = true;
            if (note) note.textContent = '';
            return;
        }
        if (modeSel) {
            const eqOpt = [...modeSel.options].find(o => o.value === 'equity');
            if (eqOpt) {
                eqOpt.disabled = !s.equity;
                eqOpt.textContent = s.equity ? 'Account equity ($)' : 'Account equity (starting capital unknown)';
            }
        }
        const useEquity = mode === 'equity' && s.equity;
        if (note) {
            // The note describes the view on screen: P&L starts at $0, equity at the capital.
            const parts = [];
            if (useEquity) {
                parts.push(`Account equity: starts from the starting capital of ${fmt.usd(s.start)} before the first session; `
                    + 'the first point after the start includes the first session\'s P&L.');
            } else {
                parts.push(`Cumulative P&L: starts at $0 before the first session; every session is included`
                    + `${s.start !== null ? ` (starting capital of ${fmt.usd(s.start)}; choose Account equity to add it)` : ''}.`);
            }
            note.textContent = parts.concat(s.notes).join(' ');
        }
        if (!this.chartsAvailable(container)) return;
        const y = useEquity ? s.equity : s.cum;
        const yTitle = useEquity ? 'Account equity ($)' : 'Cumulative net P&L ($)';
        const hoverDate = s.isDate ? '%{x|%Y-%m-%d}' : '%{x}';
        const detail = s.x.map((_, i) => {
            if (i === 0) return 'start';
            const parts = [`session P&L ${fmt.usd(s.pnl[i])}`];
            if (s.fills[i] !== null && s.fills[i] !== undefined) parts.push(`${s.fills[i]} fill${s.fills[i] === 1 ? '' : 's'}`);
            return parts.join(', ');
        });
        ResultsUI.draw(container, [{
            type: 'scatter',
            mode: 'lines',
            x: s.x,
            y,
            text: detail,
            name: `Run #${Number(run.id)}`,
            line: { color: '#f0b429', width: 2 },
            hovertemplate: `${hoverDate}<br>${yTitle}: $%{y:,.2f}<br>%{text}<extra></extra>`,
        }], ResultsUI.darkLayout({
            margin: { t: 16, b: 48 },
            xaxis: { title: { text: 'Session date' }, type: s.isDate ? 'date' : 'category', nticks: 10 },
            yaxis: { title: { text: yTitle }, ...ResultsUI.USD_TICKS, zeroline: true },
            height: 340,
            showlegend: false,
            uirevision: `run-${Number(run.id)}-${useEquity ? 'equity' : 'pnl'}`,
        }));
    }

    /** Weekday / month / hour bars from stored seasonality, or from the per-session P&L. */
    drawSeasonality(run, series) {
        const host = document.getElementById('runSeasonality');
        const headEl = document.getElementById('runSeasonalityHead');
        if (!host) return;
        const charts = [];
        const n = fmt.num;
        const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

        let daily = null;
        let dailySource = '';
        if (run.seasonality_daily && typeof run.seasonality_daily === 'object' && Object.keys(run.seasonality_daily).length) {
            daily = Object.keys(run.seasonality_daily).sort().map(d => ({ date: d.slice(0, 10), pnl: n(run.seasonality_daily[d]) }))
                .filter(d => d.pnl !== null);
            dailySource = 'stored daily P&L';
        } else if (series && series.isDate) {
            daily = series.daily;
            dailySource = 'the equity curve';
        }

        let weekday = null;
        let weekdayNote = '';
        if (run.seasonality_weekday && typeof run.seasonality_weekday === 'object' && Object.keys(run.seasonality_weekday).length) {
            weekday = WEEKDAYS.filter(d => d in run.seasonality_weekday).map(d => [d.slice(0, 3), n(run.seasonality_weekday[d])]);
        } else if (daily && daily.length) {
            const sums = {};
            daily.forEach(({ date, pnl }) => {
                const day = WEEKDAYS[(new Date(`${date}T00:00:00Z`).getUTCDay() + 6) % 7];
                sums[day] = (sums[day] || 0) + pnl;
            });
            weekday = WEEKDAYS.filter(d => d in sums).map(d => [d.slice(0, 3), sums[d]]);
            weekdayNote = ` (from ${dailySource})`;
        }
        if (weekday && weekday.length) charts.push({ key: 'weekday', title: `P&L by weekday${weekdayNote}`, rows: weekday });

        if (daily && daily.length) {
            const months = {};
            daily.forEach(({ date, pnl }) => { months[date.slice(0, 7)] = (months[date.slice(0, 7)] || 0) + pnl; });
            const rows = Object.keys(months).sort().map(m => [m, months[m]]);
            if (rows.length) charts.push({ key: 'month', title: `P&L by month (from ${dailySource})`, rows, wide: true });
        }
        if (run.seasonality_hourly && typeof run.seasonality_hourly === 'object' && Object.keys(run.seasonality_hourly).length) {
            const rows = Object.keys(run.seasonality_hourly).sort().map(h => [h, n(run.seasonality_hourly[h])]);
            charts.push({ key: 'hour', title: 'P&L by hour of entry', rows });
        }

        ResultsUI.releaseCharts(host);
        host.innerHTML = '';
        if (!charts.length) {
            host.appendChild(ResultsUI.el('p', 'plot-empty', 'No seasonality data is stored for this run.'));
            return;
        }
        if (headEl) headEl.textContent = 'Seasonality';
        if (!this.chartsAvailable(host)) return;
        // Weekday and hour share a row; the month chart (and a weekday or hour
        // chart without a partner) spans the grid. Every box is placed before
        // any is plotted, so each chart is drawn at its final width (a chart
        // drawn while it was alone in the grid kept that width when the
        // others arrived and was clipped).
        const halves = charts.filter(c => !c.wide);
        const fulls = charts.filter(c => c.wide);
        if (halves.length % 2 === 1) halves[halves.length - 1].wide = true;
        const ordered = halves.concat(fulls);
        const boxes = ordered.map((chart) => {
            const box = ResultsUI.el('div', `chart-box seasonality-chart${chart.wide ? ' wide' : ''}`);
            box.id = `runSeasonality${charts.indexOf(chart)}`;
            box.dataset.chart = chart.key;
            host.appendChild(box);
            return box;
        });
        ordered.forEach((chart, i) => {
            const box = boxes[i];
            const values = chart.rows.map(r => r[1]);
            ResultsUI.draw(box, [{
                type: 'bar',
                x: chart.rows.map(r => r[0]),
                y: values,
                marker: { color: values.map(v => (v !== null && v < 0 ? '#ff5c5c' : '#3ddc84')) },
                hovertemplate: '%{x}: $%{y:,.2f}<extra></extra>',
            }], ResultsUI.darkLayout({
                title: { text: chart.title, font: { size: 12, color: '#b4bfcc' }, x: 0.01, xanchor: 'left' },
                margin: { t: 36, b: 40, l: 64 },
                xaxis: { type: 'category' },
                yaxis: { ...ResultsUI.USD_TICKS },
                height: 260,
                showlegend: false,
            }));
        });
    }

    // ------------------------------------------------------------------
    // Multi-run comparison
    // ------------------------------------------------------------------

    async compareSelected() {
        const ids = [...this.selected];
        if (!ids.length) return;
        const content = document.getElementById('infoModalContent');
        document.getElementById('infoModalTitle').textContent = `Compare ${fmt.runs(ids.length)}`;
        ResultsUI.releaseCharts(content);  // the previous comparison's chart
        content.innerHTML = '<p class="empty-note">Loading runs...</p>';
        modalManager.open('infoModal');

        const answers = await Promise.allSettled(ids.map(id => api.getRun(id)));
        const runs = [];
        const problems = [];
        answers.forEach((a, i) => {
            if (a.status === 'fulfilled') runs.push(a.value);
            else problems.push(`Run #${ids[i]}: ${a.reason && a.reason.message}`);
        });
        ResultsUI.releaseCharts(content);  // a comparison drawn meanwhile
        content.innerHTML = '';
        const E = ResultsUI.el;
        if (problems.length) content.appendChild(E('p', 'run-warning', problems.join('\n')));
        if (!runs.length) return;

        content.appendChild(E('h5', '', 'Cumulative net P&L'));
        const chart = E('div', 'chart-box');
        chart.id = 'compareEquityPlot';
        content.appendChild(chart);
        const missing = [];
        const palette = ['#f0b429', '#4fa3ff', '#3ddc84', '#ff5c5c', '#b28cff', '#2dd4bf', '#f472b6', '#a3e635'];
        const traces = [];
        let dates = true;

        // Parameters that differ between the runs, shown with the catalog's
        // labels, units and formatting (the same reading as the run detail).
        const display = (k, v, params) => (typeof strategyUI !== 'undefined' && strategyUI.paramDisplay
            ? strategyUI.paramDisplay(k, v, params || {})
            : { label: k, text: v === undefined ? fmt.DASH : (typeof v === 'string' ? v : JSON.stringify(v)) });
        const paramKeys = new Set();
        runs.forEach(r => Object.keys(r.params || {}).forEach(k => paramKeys.add(k)));
        const differing = [...paramKeys].sort().filter(k => new Set(runs.map(r => JSON.stringify((r.params || {})[k]))).size > 1);
        // Name with its ID below (as in the runs table), so long names wrap.
        const strategyText = (r) => {
            const name = ResultsUI.strategyName(r.strategy_id);
            if (!name) return r.strategy_id || fmt.DASH;
            const cell = E('span', 'compare-strategy', name);
            cell.title = `${name}\nStrategy ID ${r.strategy_id}`;
            const id = E('code', 'compare-strategy-id', r.strategy_id);
            id.setAttribute('aria-label', `Strategy ID ${r.strategy_id}`);
            cell.append(' ', id);
            return cell;
        };
        // Legend: the run, then what tells it apart - its strategy when the
        // strategies differ, else its differing parameter values.
        const oneStrategy = new Set(runs.map(r => r.strategy_id)).size === 1;
        const legendText = (r) => {
            const bits = [];
            if (!oneStrategy) bits.push(ResultsUI.strategyName(r.strategy_id) || r.strategy_id || '');
            differing.slice(0, 2).forEach((k) => {
                const v = (r.params || {})[k];
                if (v === undefined) return;
                const d = display(k, v, r.params);
                bits.push(`${d.label} ${d.text}`);
            });
            if (!bits.length) bits.push(ResultsUI.strategyName(r.strategy_id) || r.strategy_id || '');
            return `#${Number(r.id)} ${bits.filter(Boolean).join(', ')}`;
        };
        runs.forEach((run, i) => {
            const s = ResultsUI.equitySeries(run);
            if (!s) { missing.push(`#${run.id}`); return; }
            dates = dates && s.isDate;
            traces.push({
                type: 'scatter', mode: 'lines', x: s.x, y: s.cum,
                name: ResultsUI.plotText(legendText(run)),
                line: { color: palette[i % palette.length], width: 2 },
                hovertemplate: `#${Number(run.id)}<br>%{x}<br>$%{y:,.2f}<extra></extra>`,
            });
        });
        if (missing.length) content.appendChild(E('p', 'plot-note', `No equity curve stored for ${missing.join(', ')}.`));

        const table = E('table', 'runs-table compare-table');
        table.style.setProperty('--compare-runs', String(runs.length));
        const thead = document.createElement('thead');
        const hr = document.createElement('tr');
        hr.appendChild(E('th', '', 'Metric'));
        runs.forEach(r => hr.appendChild(E('th', '', `#${Number(r.id)}`)));
        thead.appendChild(hr);
        table.appendChild(thead);
        const tbody = document.createElement('tbody');
        const sourceBadge = (r) => {
            const source = r.data_source || 'unknown';
            const badge = E('span', `source-badge source-${source}`, source);
            badge.title = source === 'live' ? 'Backtested on the 0dtespx platform'
                : (source === 'mock' ? 'Synthetic result from the offline mock' : 'Stored before runs were tagged with their source');
            return badge;
        };
        // The window each run covered (a cached run from an earlier day covers fewer sessions).
        const newest = runs.reduce((best, r) => windowFmt.newer(best, r), null);
        const windowCell = (r) => {
            const t = ResultsUI.windowTexts(r);
            const older = windowFmt.known(r) && newest && r.window_to < newest.window_to;
            const cell = E('span', `compare-window${older ? ' is-older' : ''}`, windowFmt.text(r));
            cell.title = older ? `${t.windowTitle} It ends before ${windowFmt.date(newest.window_to)}, the newest window `
                + 'of these runs, so it covers fewer sessions.' : t.windowTitle;
            return cell;
        };
        const slippageCell = (r) => {
            const t = ResultsUI.windowTexts(r);
            const cell = E('span', '', t.slippage);
            cell.title = t.slippageTitle;
            return cell;
        };
        const rows = [
            ['Strategy', strategyText],
            ['Source', sourceBadge],
            ['Backtest window', windowCell],
            ['Slippage', slippageCell],
            ['Total P&L', r => fmt.usd(r.total_pnl)],
            ['CAGR', r => fmt.pct(r.cagr_pct)],
            ['Max drawdown', r => fmt.drawdown(r.max_drawdown, r.max_drawdown_pct)],
            ['Sharpe ratio', r => fmt.fixed(r.sharpe_ratio, 3)],
            ['Calmar ratio', r => fmt.fixed(r.calmar_ratio, 3)],
            ['MAR ratio', r => fmt.fixed(r.mar_ratio, 3)],
            ['Win rate', r => fmt.pct(r.win_rate)],
            ['Profit factor', r => fmt.fixed(r.profit_factor, 3)],
            ['Trades / sessions', r => `${fmt.count(r.trade_count)} ${r.stats_basis === 'session' ? 'sessions' : 'trades'}`],
        ];
        differing.forEach((k) => {
            const label = display(k, undefined, {}).label;
            rows.push([label, (r) => {
                const v = (r.params || {})[k];
                return v === undefined ? fmt.DASH : display(k, v, r.params).text;
            }, k]);
        });
        rows.forEach(([label, fn, param]) => {
            const tr = document.createElement('tr');
            if (param) tr.dataset.param = param;
            const head = E('td', param ? 'compare-param' : '', label);
            if (param) head.title = `Parameter ${param}`;
            else if (ResultsUI.labelDescription(label)) head.title = ResultsUI.labelDescription(label);
            tr.appendChild(head);
            runs.forEach((r) => {
                const value = fn(r);
                const td = E('td', '');
                if (value instanceof Node) td.appendChild(value); else td.textContent = String(value);
                tr.appendChild(td);
            });
            tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        const wrap = E('div', 'runs-table-container');
        wrap.appendChild(table);
        content.appendChild(E('h5', '', 'Metrics and differing parameters'));
        content.appendChild(wrap);

        if (!traces.length) {
            chart.appendChild(E('p', 'plot-empty', 'None of the selected runs has an equity curve.'));
            return;
        }
        if (!this.chartsAvailable(chart)) return;
        ResultsUI.draw(chart, traces, ResultsUI.darkLayout({
            margin: { t: 16 },
            xaxis: { title: { text: 'Session date' }, type: dates ? 'date' : 'category' },
            yaxis: { title: { text: 'Cumulative net P&L ($)' }, ...ResultsUI.USD_TICKS },
            height: 380,
            showlegend: true,
            uirevision: `compare-${runs.map(r => Number(r.id)).join(',')}`,
        }));
    }

    // ------------------------------------------------------------------
    // Import / export
    // ------------------------------------------------------------------

    async exportRuns() {
        const batchId = this.filters.batch_id !== '' ? Number(this.filters.batch_id) : null;
        try {
            const res = await api.listRuns({ limit: 1, offset: 0, ...(batchId !== null ? { batch_id: batchId } : {}) });
            if (!res || !Number(res.total)) {
                alertModal.show('Results', batchId !== null ? `Sweep #${batchId} has no runs to export.` : 'No runs to export.');
                return;
            }
            this.renderStatusLine(`Exporting${batchId !== null ? ` sweep #${batchId}` : ''}\u2026`);
            const exported = await api.exportRuns({ format: 'json', batchId });
            const { blob, total } = exported;
            // A one-sweep export says so in its name: runs_sweep12_<stamp>.json.
            const filename = batchId !== null
                ? (/^runs_/.test(exported.filename)
                    ? exported.filename.replace(/^runs_/, `runs_sweep${batchId}_`)
                    : `runs_sweep${batchId}_${exported.filename}`)
                : exported.filename;
            const url = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = filename;
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            const count = total !== null ? total : Number(res.total);
            this.lastExport = { filename, total: count, bytes: blob.size };
            this.renderStatusLine(`Exported ${count.toLocaleString()} run${count === 1 ? '' : 's'}`
                + `${batchId !== null ? ` of sweep #${batchId}` : ''} to ${filename} `
                + `(${fmt.bytes(blob.size)}).`);
        } catch (error) {
            this.renderStatusLine('');
            alertModal.show('Export Runs Failed', error.message);
        }
    }

    importRuns() {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = '.json';
        input.id = 'importRunsFile';
        input.hidden = true;
        // Kept in the document while the file dialog is open; removed on pick or cancel.
        const stale = document.getElementById('importRunsFile');
        if (stale) stale.remove();
        document.body.appendChild(input);
        input.addEventListener('cancel', () => input.remove());

        input.onchange = async (e) => {
            const file = e.target.files[0];
            input.remove();
            if (!file) return;
            let data;
            try {
                data = JSON.parse(await file.text());
            } catch (error) {
                alertModal.show('Import Runs Failed', `${file.name} is not valid JSON: ${error.message}`);
                return;
            }
            await this.importRunData(data, file.name);
        };

        input.click();
    }

    /**
     * Import an export file ({format_version, runs, count} or a bare list).
     * Rows without data_source are only imported when the user tags them
     * (as mock, the safe choice: a run is never relabelled as live).
     */
    async importRunData(data, label = 'the file') {
        const runs = Array.isArray(data) ? data : ((data && data.runs) || []);
        if (!Array.isArray(runs) || !runs.length) {
            alertModal.show('Import Runs', `${label} contains no runs.`);
            return null;
        }
        const untagged = runs.filter(r => r && typeof r === 'object' && r.data_source !== 'live' && r.data_source !== 'mock').length;
        let defaultDataSource = null;
        if (untagged) {
            const tag = await alertModal.confirm('Import Runs',
                `${untagged} of ${fmt.runs(runs.length)} in ${label} `
                + (untagged === 1
                    ? 'does not say whether it is a live platform backtest or a mock result. Tag it as mock (synthetic)? '
                    : 'do not say whether they are live platform backtests or mock results. Tag them as mock (synthetic)? ')
                + 'Choose "Skip them" to import only the tagged runs.',
                { okLabel: 'Tag as mock', cancelLabel: 'Skip them' });
            if (tag) defaultDataSource = 'mock';
        }
        let result;
        try {
            result = await api.importRuns(runs, { defaultDataSource });
        } catch (error) {
            alertModal.show('Import Runs Failed', error.message);
            return null;
        }
        const errors = (result && result.errors) || [];
        if (result && Number(result.imported) > 0) ResultsUI.cacheChanged('runs imported');
        const declared = data && !Array.isArray(data) && Number.isFinite(Number(data.count)) ? Number(data.count) : null;
        const lines = [`Imported ${result.imported} of ${fmt.runs(runs.length)}; `
            + `skipped ${result.skipped} already stored (same parameters and code); ${errors.length} rejected.`];
        if (declared !== null && declared !== runs.length) {
            lines.push(`The file says it holds ${declared} runs but lists ${runs.length}: it may be truncated.`);
        }
        if (errors.length) {
            lines.push(...errors.slice(0, 8).map(e => ResultsUI.importErrorText(e)));
            if (errors.length > 8) lines.push(`... ${errors.length - 8} more`);
        }
        alertModal.show('Import Runs', lines.join('\n'));
        await this.loadRuns();
        return result;
    }
}

const resultsUI = new ResultsUI();