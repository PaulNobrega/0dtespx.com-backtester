/**
 * Queue management UI: one card per sweep batch with live progress, rate,
 * ETA and timing, plus the batch controls.
 *
 * Other views are told about changes through DOM events, never through
 * globals:
 *   sweeps:loaded  detail {sweeps}              every refresh
 *   runs:changed   detail {batchIds, finished | deleted}  a batch processed runs,
 *                  finished or was deleted (Results then reloads the table; the
 *                  chart dataset at once only on finished / deleted)
 *   results:show   detail {batchId, pareto, status}  "View runs" / "View Pareto" / "Errors"
 */

const ACTIVE_STATUSES = ['queued', 'running', 'paused'];
const TERMINAL_STATUSES = ['completed', 'cancelled', 'failed'];

class QueueUI {
    constructor() {
        this.sweeps = [];
        this.progress = {};          // batch id -> last /progress answer
        this.finalProgress = {};     // batch id -> /progress answer once finished (final rate)
        this._seen = new Map();      // batch id -> {status, done} from the previous refresh
        this._loaded = false;
        this.refreshInterval = null;
        this.tickInterval = null;
        this._loading = null;
    }

    async init() {
        document.getElementById('pauseBtn').addEventListener('click', () => this.controlAllSweeps('pause'));
        document.getElementById('resumeBtn').addEventListener('click', () => this.controlAllSweeps('resume'));
        document.getElementById('resumeInterruptedBtn')
            .addEventListener('click', () => this.controlAllSweeps('restart'));
        document.getElementById('cancelBtn').addEventListener('click', () => this.controlAllSweeps('cancel'));
        const deleteAllBtn = document.getElementById('deleteAllSweepsBtn');
        if (deleteAllBtn) deleteAllBtn.addEventListener('click', () => this.deleteAllCompleted());

        // Card buttons are delegated; no inline handlers with interpolated values.
        const list = document.getElementById('sweepList');
        list.addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-action]');
            if (!btn) return;
            const id = Number(btn.dataset.id);
            if (!Number.isInteger(id)) return;
            const action = btn.dataset.action;
            // The card a person acted on is kept in full view inside the list
            // (Results scrolls the page; coming back finds the card there).
            if (['runs', 'pareto', 'errors'].includes(action)) this.revealCard(id);
            if (action === 'pause' || action === 'resume' || action === 'cancel' || action === 'restart') {
                this.controlSweep(id, action);
            }
            else if (action === 'errors') this.showErrors(id);
            else if (action === 'delete') this.deleteSweep(id);
            else if (action === 'runs') this.showInResults(id, {});
            else if (action === 'pareto') this.showInResults(id, { pareto: true });
            else if (action === 'best') this.openRun(Number(btn.dataset.run));
        });
        // Tabbing to a card's button brings the whole card into view inside
        // the list (the browser alone scrolls only as far as the button).
        list.addEventListener('focusin', (e) => {
            if (this._restoringFocus) return;
            const card = e.target && e.target.closest ? e.target.closest('article.sweep-card') : null;
            if (card && typeof e.target.matches === 'function' && e.target.matches(':focus-visible')) {
                this.scrollCardIntoList(list, card);
            }
        });
        // The list's height follows its first cards (fitList): on a width
        // change (cards wrap), when it first shows, and on a window resize.
        if (typeof ResizeObserver === 'function') {
            let width = null;
            new ResizeObserver((entries) => {
                const w = entries.length ? Math.round(entries[entries.length - 1].contentRect.width) : null;
                if (w === width) return;
                width = w;
                this.fitList();
            }).observe(list);
        }
        window.addEventListener('resize', () => this.fitList());
        // A newer window seen: the cards' window lines compare with it.
        if (typeof latestWindows !== 'undefined') latestWindows.on(() => { if (this._loaded) this.renderSweeps(); });

        await this.loadSweeps();

        // Polling is the fallback; /ws events (sweepEvents) update cards at once.
        this.setPollInterval(typeof sweepEvents !== 'undefined' && sweepEvents.connected ? 15000 : 4000);
        if (typeof sweepEvents !== 'undefined') sweepEvents.on(m => this.onSweepEvent(m));
        // The elapsed/ETA text ticks every second.
        this.tickInterval = setInterval(() => this.tick(), 1000);
    }

    /**
     * Refresh the list (and the progress of active batches). Calls made while
     * a load is in flight share one follow-up load, started once it settles:
     * that load may have read the list before the change it was called for
     * (a sweep_status "completed" arriving while the "running" one's request
     * is out), so the follow-up is what makes the last event show at once.
     */
    loadSweeps() {
        if (this._loading) {
            if (!this._reload) {
                const again = () => {
                    this._reload = null;
                    return this.loadSweeps();
                };
                this._reload = this._loading.then(again, again);
            }
            return this._reload;
        }
        this._loading = this._load().finally(() => { this._loading = null; });
        return this._loading;
    }

    async _load() {
        let sweeps;
        try {
            sweeps = await api.listSweeps();
        } catch (error) {
            this.renderLoadError(error);
            return;
        }
        this.sweeps = Array.isArray(sweeps) ? sweeps : [];
        await this.loadProgress();
        this.detectChanges();
        this.renderSweeps();
        this.updateStats();
        document.dispatchEvent(new CustomEvent('sweeps:loaded', { detail: { sweeps: this.sweeps } }));
    }

    /** GET /api/sweeps/{id}/progress for active batches (counts may be fresher than the list). */
    async loadProgress() {
        const active = this.sweeps.filter(s => ACTIVE_STATUSES.includes(s.status));
        // A finished batch is asked once, so its final rate has the same basis
        // as the live one (the backend's active, unpaused time).
        const finished = this.sweeps
            .filter(s => TERMINAL_STATUSES.includes(s.status) && !(s.id in this.finalProgress))
            .slice(0, QueueUI.FINAL_PROGRESS_PER_REFRESH);
        const asked = active.concat(finished);
        const answers = await Promise.allSettled(asked.map(s => api.getSweepProgress(s.id)));
        const next = {};
        const fetchedAt = Date.now();
        answers.forEach((res, i) => {
            const sweep = asked[i];
            const value = res.status === 'fulfilled' && res.value ? { ...res.value, fetchedAt } : null;
            if (ACTIVE_STATUSES.includes(sweep.status)) {
                // fetchedAt lets the ETA count down between refreshes.
                if (value) next[sweep.id] = value;
            } else if (!value || TERMINAL_STATUSES.includes(value.status)) {
                this.finalProgress[sweep.id] = value;  // null: not asked again
            }
        });
        this.progress = next;
        const live = new Set(this.sweeps.map(s => s.id));
        Object.keys(this.finalProgress).forEach((id) => { if (!live.has(Number(id))) delete this.finalProgress[id]; });
    }

    /** Finished batches whose final progress is fetched per refresh (the rest follow). */
    static FINAL_PROGRESS_PER_REFRESH = 12;

    /** The progress answer the card uses: live while active, the final one once finished. */
    progressOf(sweep) {
        const id = Number(sweep.id);
        return ACTIVE_STATUSES.includes(sweep.status) ? this.progress[id] : (this.finalProgress[id] || null);
    }

    static counts(sweep, progress) {
        const p = progress || {};
        const pick = (a, b) => (Number.isFinite(Number(a)) && a !== null ? Number(a) : Number(b) || 0);
        const completed = pick(p.completed, sweep.completed_count);
        const skipped = pick(p.skipped, sweep.skipped_count);
        const failed = pick(p.failed, sweep.failed_count);
        const total = pick(p.total, sweep.total_combinations);
        return { completed, skipped, failed, total, done: completed + skipped + failed };
    }

    /**
     * True when a finished sweep was stopped by the server, so the queue offers
     * a Resume (``restart``): a batch this server closed carries
     * ``interrupt_reason``; one an older build closed says so in its message.
     * A sweep cancelled by a person is not one.
     */
    static isResumable(sweep) {
        if (sweep.interrupt_reason) return true;
        const message = String((sweep && sweep.error_message) || '').toLowerCase();
        return message.includes('server shut down') || message.includes('server process running this sweep stopped');
    }

    /** Short card names of the modes (the builder's #sweepMode option says more). */
    static MODE_LABELS = {
        grid: 'Grid search',
        optuna: 'Optuna TPE',
        genetic: 'Genetic algorithm',
        pareto: 'Pareto (NSGA-II)',
    };

    /** The card's short name for a mode, else the Sweep Builder's option text, else the mode itself. */
    static modeLabel(mode) {
        if (QueueUI.MODE_LABELS[mode]) return QueueUI.MODE_LABELS[mode];
        return QueueUI.modeOptionText(mode);
    }

    /** The Sweep Builder's full name for a mode (its #sweepMode option). */
    static modeOptionText(mode) {
        const opt = typeof document !== 'undefined'
            ? [...document.querySelectorAll('#sweepMode option')].find(o => o.value === mode) : null;
        return opt ? opt.textContent.trim() : String(mode || fmt.DASH);
    }

    /** "Max drawdown % (min)": the metric label without its unit parentheses, then the direction. */
    static objectiveText(metric, direction) {
        const label = metricCatalog.label(metric).replace(/\s*\((%|\$)\)\s*$/, ' $1');
        return `${label} (${direction === 'minimize' ? 'min' : 'max'})`;
    }

    /**
     * A stored failure reason in the words the builder uses (catalog labels
     * for NAME=value pairs, structure names, no file paths), as the Validate
     * result and the import report show generator messages.
     */
    static errorWords(text) {
        const raw = String(text ?? '').trim();
        if (!raw || raw === 'None') return '';
        return typeof StrategyUI !== 'undefined' && StrategyUI.userWarning ? StrategyUI.userWarning(raw) : raw;
    }

    /** "Display name (strategy_id)" of a run's strategy, or the id when it is not in the library. */
    static strategyWho(strategyId) {
        const sid = String(strategyId ?? '');
        const lib = (typeof strategyUI !== 'undefined' && strategyUI.strategies) || [];
        const s = lib.find(x => x.strategy_id === sid);
        return s && s.name && s.name !== sid ? `${s.name} (${sid})` : sid;
    }

    /**
     * What bounds the sweep's backtests: "Trials: N" when n_trials was set
     * (optuna / pareto; it overrides the budget), otherwise the budget share,
     * with population x generations for a genetic sweep that set both.
     */
    entryWindowHtml(sweep) {
        const cfg = sweep && sweep.entry_window_config;
        if (!cfg || typeof cfg !== 'object') return '';
        const parts = [];
        if (cfg.ENTRY_WINDOW_MINUTES) parts.push('window duration');
        if (cfg.SCAN_INTERVAL_MINUTES) parts.push('scan interval');
        if (cfg.ENTRY_TIME_START || cfg.ENTRY_TIME_END) parts.push('entry time');
        if (cfg.ENTRY_MODE) parts.push('entry mode');
        if (!parts.length) return '';
        return `<span title="Sweeps ${this.escape(parts.join(', '))}">Timing: <strong>${this.escape(parts.join(', '))}</strong></span>`;
    }

    budgetHtml(sweep) {
        const e = (v) => this.escape(v);
        const p = (sweep && sweep.optimizer_params) || {};
        const mode = sweep.sweep_mode;
        const knobs = (mode === 'optuna' || mode === 'pareto') ? (p.optuna_params || {})
            : (mode === 'genetic' ? (p.genetic_params || {}) : {});
        const trials = Number(knobs.n_trials);
        if ((mode === 'optuna' || mode === 'pareto') && Number.isInteger(trials) && trials > 0) {
            return `<span title="Trials per strategy (they replace the budget share)">Trials: ${e(trials.toLocaleString())} per strategy</span>`;
        }
        const budget = sweep.budget_pct != null ? `${e(sweep.budget_pct)}%` : fmt.DASH;
        const pop = Number(knobs.population_size);
        const gens = Number(knobs.generations);
        const cap = mode === 'genetic' && Number.isInteger(pop) && Number.isInteger(gens) && pop > 0 && gens > 0
            ? `; at most ${(pop * gens).toLocaleString()} backtests per strategy (population ${pop.toLocaleString()} \u00d7 ${gens.toLocaleString()} generations)` : '';
        return `<span>Budget: ${budget}${e(cap)}</span>`;
    }

    /** Fire runs:changed when a batch processed more runs or reached a terminal status. */
    detectChanges() {
        const changed = [];
        const finished = [];
        const said = [];
        this.sweeps.forEach((s) => {
            const c = QueueUI.counts(s, this.progress[s.id]);
            const prev = this._seen.get(s.id);
            if (this._loaded) {
                if (prev ? (prev.done !== c.done || prev.status !== s.status) : c.done > 0) changed.push(s.id);
                // A batch first seen already finished (it ran between two refreshes) counts too.
                if (TERMINAL_STATUSES.includes(s.status) && (!prev || !TERMINAL_STATUSES.includes(prev.status))) {
                    finished.push(s.id);
                    said.push(`Sweep #${s.id} ${s.name ? `"${s.name}" ` : ''}${s.status}: `
                        + `${c.done.toLocaleString()} of ${c.total.toLocaleString()} processed.`);
                } else if (prev && prev.status !== s.status && ['running', 'paused'].includes(s.status)) {
                    said.push(`Sweep #${s.id} ${s.name ? `"${s.name}" ` : ''}${s.status === 'running' ? 'is running' : 'is paused'}.`);
                }
            }
            this._seen.set(s.id, { status: s.status, done: c.done });
        });
        if (said.length) this.announce(said.join(' '));
        const live = new Set(this.sweeps.map(s => s.id));
        [...this._seen.keys()].forEach((id) => { if (!live.has(id)) this._seen.delete(id); });
        this._loaded = true;
        if (changed.length || finished.length) {
            document.dispatchEvent(new CustomEvent('runs:changed', {
                detail: { batchIds: [...new Set(changed.concat(finished))], finished },
            }));
        }
    }

    escape(value) {
        return fmt.escape(value);
    }

    strategyNames(sweep) {
        const ids = Array.isArray(sweep.strategy_ids) ? sweep.strategy_ids : [];
        const lib = (typeof strategyUI !== 'undefined' && strategyUI.strategies) || [];
        return ids.map((id) => {
            const s = lib.find(x => x.id === id);
            return s ? (s.name || s.strategy_id) : id;
        });
    }

    objectivesOf(sweep) {
        if (Array.isArray(sweep.objectives) && sweep.objectives.length) {
            return sweep.objectives
                .filter(o => o && o.metric)
                .map(o => ({ metric: o.metric, direction: o.direction || metricCatalog.direction(o.metric) }));
        }
        if (sweep.objective_metric) {
            return [{
                metric: sweep.objective_metric,
                direction: sweep.objective_direction || metricCatalog.direction(sweep.objective_metric),
            }];
        }
        return [];
    }

    /**
     * One line from SweepBatch.optimizer_params (the resolved spec stored with
     * the batch: search_space, optuna_params / genetic_params incl. the
     * generated seed), or '' when the backend sent none.
     */
    settingsText(sweep) {
        const p = sweep && sweep.optimizer_params;
        if (!p || typeof p !== 'object') return '';
        const parts = [];
        if (Number.isFinite(Number(p.search_space)) && p.search_space !== null) {
            parts.push(`Search space ${Number(p.search_space).toLocaleString()}`);
        }
        const knobs = sweep.sweep_mode === 'genetic' ? p.genetic_params
            : (sweep.sweep_mode === 'optuna' || sweep.sweep_mode === 'pareto') ? p.optuna_params : null;
        // The Sweep Builder's field names (index.html), not the API keys.
        const names = {
            n_trials: 'Trials', seed: 'Seed', timeout_s: 'Timeout', population_size: 'Population',
            generations: 'Generations', mutation_rate: 'Mutation rate', crossover_rate: 'Crossover rate',
            elitism_size: 'Elitism size', tournament_size: 'Tournament size',
        };
        if (knobs && typeof knobs === 'object') {
            Object.keys(knobs).forEach((k) => {
                const v = knobs[k];
                if (v === null || v === undefined || typeof v === 'object') return;
                // Counts get thousands separators like every other count; a seed stays as typed.
                const shown = typeof v === 'number' && Number.isInteger(v) && k !== 'seed' ? v.toLocaleString() : v;
                parts.push(`${names[k] || k} ${k === 'timeout_s' ? `${shown} s` : shown}`);
            });
        }
        return parts.length ? `Settings: ${parts.join(' \u00b7 ')}` : '';
    }

    /**
     * The sweep's backtest window, when its completed runs (cached ones
     * included: GET /api/sweeps ``window``) recorded one: "Window: Jun 16,
     * 2022 - Dec 22, 2026". Amber when those runs end on different sessions
     * or before the newest window seen for the sweep's data source.
     */
    windowHtml(sweep) {
        const w = sweep && sweep.window;
        if (typeof windowFmt === 'undefined' || !windowFmt.known(w)) return '';
        const e = (v) => this.escape(v);
        const source = sweep.data_source;
        const seen = typeof latestWindows !== 'undefined' && (source === 'live' || source === 'mock')
            ? latestWindows.get(source) : null;
        const newer = windowFmt.known(seen) && seen.window_to > w.window_to ? seen : null;
        const notes = [];
        let stale = false;
        if (w.windows_differ && w.window_to_min && w.window_to_min < w.window_to) {
            notes.push(`some runs end earlier (the earliest on ${windowFmt.date(w.window_to_min)})`);
            stale = true;
        } else if (w.windows_differ) {
            notes.push('its runs cover different ranges of sessions');
            stale = true;
        }
        if (newer) {
            notes.push(`ends before the newest window seen (${windowFmt.date(newer.window_to)})`);
            stale = true;
        }
        const unknown = Number(w.runs_without_window) || 0;
        if (unknown) notes.push(`${fmt.plural(unknown, 'run')} without a recorded window`);
        const text = `Window: ${windowFmt.range(w.window_from, w.window_to)}${notes.length ? ` \u00b7 ${notes.join('; ')}` : ''}`;
        const title = `Backtest window of the sweep's ${fmt.plural(Number(w.runs_with_window) || 0, 'completed run')} with a `
            + 'recorded window (cached ones included): every backtest covers the platform\'s full history, which grows by '
            + 'one session each trading day.'
            + (stale ? ' Runs ending earlier cover fewer sessions: tick "Overwrite existing runs" in the Sweep Builder to '
                + 'backtest them again.' : '');
        return `<p class="sweep-window${stale ? ' is-stale' : ''}" title="${e(title)}">${e(text)}</p>`;
    }

    /**
     * Live updates from /ws. sweep_progress refreshes the card counts in
     * place (no request); sweep_status reloads the list, which also tells
     * Results. Polling keeps running, slower while the socket is up.
     */
    onSweepEvent(message) {
        if (message.type === 'connected' || message.type === 'disconnected') {
            this.setPollInterval(message.type === 'connected' ? 15000 : 4000);
            if (message.type === 'connected') this.loadSweeps();
            return;
        }
        const id = Number(message.batch_id);
        if (!Number.isInteger(id)) return;
        if (message.type === 'sweep_status') {
            this.loadSweeps();
            return;
        }
        if (message.type !== 'sweep_progress') return;
        const sweep = this.sweeps.find(s => s.id === id);
        if (!sweep) {
            this.loadSweeps();
            return;
        }
        const prev = this.progress[id] || {};
        this.progress[id] = {
            ...prev,
            batch_id: id,
            total: message.total ?? prev.total,
            completed: message.completed ?? prev.completed,
            skipped: message.skipped ?? prev.skipped,
            failed: message.failed ?? prev.failed,
            fetchedAt: prev.fetchedAt,
        };
        // One event per candidate: coalesce the re-renders.
        this._pendingCards = this._pendingCards || new Set();
        this._pendingCards.add(id);
        if (this._flushTimer) return;
        this._flushTimer = setTimeout(() => {
            this._flushTimer = null;
            const ids = [...this._pendingCards];
            this._pendingCards.clear();
            ids.forEach((bid) => {
                const s = this.sweeps.find(x => x.id === bid);
                if (s) this.renderCard(s);
            });
            this.updateStats();
            this.detectChanges();
        }, 250);
    }

    setPollInterval(ms) {
        if (this._pollMs === ms) return;
        this._pollMs = ms;
        clearInterval(this.refreshInterval);
        this.refreshInterval = setInterval(() => this.loadSweeps(), ms);
    }

    /** Re-render one card (keeps the others, and focus outside it, untouched). */
    renderCard(sweep) {
        const el = document.querySelector(`#sweepList [data-batch="${Number(sweep.id)}"]`);
        if (!el) return;
        const list = document.getElementById('sweepList');
        const focus = this.focusInList();
        const anchor = this.scrollAnchor(list);
        const tpl = document.createElement('template');
        tpl.innerHTML = this.cardHtml(sweep).trim();
        const next = tpl.content.firstElementChild;
        if (!next) return;
        el.replaceWith(next);
        this.restoreScroll(list, anchor);
        this.restoreFocus(focus);
        this.fitList();
    }

    // ----- The list as its own scroll region -----

    /** Cards the list shows in full; the next one peeks in below them. */
    static VISIBLE_CARDS = 3;

    /**
     * Is ``el`` rendered? A card in the folded finished list is not (newer
     * browsers keep its boxes, hidden by content-visibility, so client rects
     * alone do not tell).
     */
    static shown(el) {
        if (!el) return false;
        if (typeof el.checkVisibility === 'function') return el.checkVisibility();
        return el.getClientRects().length > 0;
    }

    /** The list is never fitted shorter than this (px), nor taller than the window. */
    static MIN_LIST_HEIGHT = 240;

    /**
     * Fit the list's scroll region (--queue-max-height) to its first
     * VISIBLE_CARDS cards plus a peek of the next one, measured on the cards
     * as rendered (heights differ: active cards carry more lines), and never
     * taller than the window. With no further card shown (a short list, or
     * the finished ones folded away) the list is not capped. Done after the
     * current layout pass; the CSS max-height applies until then.
     */
    fitList() {
        if (this._fitFrame) return;
        const run = () => {
            this._fitFrame = null;
            const list = document.getElementById('sweepList');
            if (!list || !list.getClientRects().length) return;
            const cards = [...list.querySelectorAll('article.sweep-card')].filter(c => QueueUI.shown(c));
            const next = cards[QueueUI.VISIBLE_CARDS];
            let value = 'none';
            if (next) {
                const top = next.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
                const peek = Math.min(Math.max(next.offsetHeight * 0.3, 44), 96);
                const room = Math.max(QueueUI.MIN_LIST_HEIGHT, window.innerHeight - 24);
                value = `${Math.round(Math.max(QueueUI.MIN_LIST_HEIGHT, Math.min(top + peek, room)))}px`;
            }
            if (list.style.getPropertyValue('--queue-max-height') !== value) {
                list.style.setProperty('--queue-max-height', value);
            }
            list.classList.toggle('is-scrollable', value !== 'none');
        };
        this._fitFrame = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(run) : setTimeout(run, 0);
    }

    /**
     * Where the list is scrolled to, to keep it across a re-render: at the
     * top (new sweeps then show), else the first card in view and its offset.
     */
    scrollAnchor(list) {
        if (!list || list.scrollTop <= 1) return { top: true };
        const lr = list.getBoundingClientRect();
        const card = [...list.querySelectorAll('article.sweep-card')]
            .find(c => QueueUI.shown(c) && c.getBoundingClientRect().bottom > lr.top + 1);
        return {
            top: false,
            scrollTop: list.scrollTop,
            batch: card ? card.dataset.batch : null,
            offset: card ? card.getBoundingClientRect().top - lr.top : 0,
        };
    }

    /** Scroll back to ``anchor``: the same card at the same place, else the same scroll offset. */
    restoreScroll(list, anchor) {
        if (!list || !anchor) return;
        if (anchor.top) {
            if (list.scrollTop) list.scrollTop = 0;
            return;
        }
        const card = anchor.batch
            ? list.querySelector(`article.sweep-card[data-batch="${CSS.escape(String(anchor.batch))}"]`) : null;
        if (card && QueueUI.shown(card)) {
            const target = list.scrollTop + (card.getBoundingClientRect().top - list.getBoundingClientRect().top) - anchor.offset;
            list.scrollTop = Math.max(0, target);
        } else {
            list.scrollTop = anchor.scrollTop;
        }
    }

    /** Scroll the list (never the page) so ``card`` is in full view, or its top when it is taller. */
    scrollCardIntoList(list, card) {
        if (!list || !card || !QueueUI.shown(card)) return;
        const lr = list.getBoundingClientRect();
        const cr = card.getBoundingClientRect();
        const pad = 6;
        const above = cr.top - (lr.top + pad);
        const below = cr.bottom - (lr.top + list.clientHeight - pad);
        if (above < 0) list.scrollTop += above;
        else if (below > 0) list.scrollTop += Math.min(below, above);
    }

    /**
     * Bring a sweep's card into view inside the list (its finished list is
     * opened when the card is folded away), optionally with a short
     * highlight and the focus on its first button. False when no card shows
     * the sweep.
     */
    revealCard(batchId, { focus = false, highlight = false } = {}) {
        const list = document.getElementById('sweepList');
        const card = list ? list.querySelector(`article.sweep-card[data-batch="${CSS.escape(String(batchId))}"]`) : null;
        if (!card) return false;
        const box = card.closest('details');
        if (box && !box.open) {
            box.open = true;
            this._finishedOpen = true;
            this.fitList();
        }
        this.scrollCardIntoList(list, card);
        if (highlight) {
            this._revealed = { batch: String(batchId), until: Date.now() + QueueUI.REVEAL_MS };
            card.classList.add('is-revealed');
            clearTimeout(this._revealTimer);
            this._revealTimer = setTimeout(() => {
                this._revealed = null;
                document.querySelectorAll('#sweepList article.sweep-card.is-revealed').forEach(c => c.classList.remove('is-revealed'));
            }, QueueUI.REVEAL_MS);
        }
        if (focus) {
            const target = card.querySelector('button[data-action]') || card;
            if (target === card) card.tabIndex = -1;
            this._restoringFocus = true;
            try {
                target.focus({ preventScroll: true });
            } finally {
                this._restoringFocus = false;
            }
        }
        return true;
    }

    /** How long a revealed card stays highlighted (ms). */
    static REVEAL_MS = 1800;

    /** Polite announcement of what changed (#queueAnnounce): the list itself is not a live region. */
    announce(text) {
        const el = document.getElementById('queueAnnounce');
        if (!el || !text) return;
        // The same sentence twice in a row is announced again.
        el.textContent = el.textContent === text ? `${text}\u00a0` : text;
    }

    /**
     * What has the focus inside the sweep list, to give it back after a
     * re-render: {batch, action} for a card control, {summary} for the
     * finished list's toggle, else null.
     */
    focusInList() {
        const list = document.getElementById('sweepList');
        const active = document.activeElement;
        if (!list || !active || !list.contains(active)) return null;
        if (active.matches('details.finished-sweeps > summary')) return { summary: true };
        const card = active.closest('[data-batch]');
        if (!card) return null;
        return { batch: card.dataset.batch, action: active.dataset ? active.dataset.action || null : null };
    }

    /** Pause becomes Resume (and back) on the same card: the focus follows to the new button. */
    static FOCUS_SUCCESSOR = {
        pause: ['resume'], resume: ['pause'], cancel: ['runs'], delete: ['runs'],
        restart: ['pause'],  // a resumed sweep runs: Pause is its next control
    };

    /**
     * Put the focus back after a re-render: the same control of the same
     * card, else the control that replaced it (Pause -> Resume), else the
     * card's first button, else the card itself. Never left on the page body.
     */
    restoreFocus(focus) {
        if (!focus) return;
        // Given back without moving the list (focusin would scroll to the card).
        this._restoringFocus = true;
        try {
            this.restoreFocusNow(focus);
        } finally {
            this._restoringFocus = false;
        }
    }

    restoreFocusNow(focus) {
        const list = document.getElementById('sweepList');
        if (!list) return;
        if (focus.summary) {
            const summary = list.querySelector('details.finished-sweeps > summary');
            if (summary) summary.focus({ preventScroll: true });
            return;
        }
        const card = list.querySelector(`[data-batch="${CSS.escape(String(focus.batch))}"]`);
        if (!card) return;
        const actions = focus.action ? [focus.action, ...(QueueUI.FOCUS_SUCCESSOR[focus.action] || [])] : [];
        let target = null;
        for (const action of actions) {
            target = card.querySelector(`button[data-action="${CSS.escape(action)}"]`);
            if (target) break;
        }
        if (!target) target = card.querySelector('button[data-action]');
        if (!target) {
            card.tabIndex = -1;
            target = card;
        }
        // A card inside the collapsed finished list cannot take the focus.
        const box = target.closest('details');
        if (box && !box.open) {
            const summary = box.querySelector(':scope > summary');
            if (summary) summary.focus({ preventScroll: true });
            return;
        }
        target.focus({ preventScroll: true });
    }

    /** Seconds since the batch started (to its end when finished), or null. */
    static elapsedSeconds(sweep, now = Date.now()) {
        const start = fmt.parseTime(sweep.started_at);
        if (!start) return null;
        const end = TERMINAL_STATUSES.includes(sweep.status) ? fmt.parseTime(sweep.completed_at || sweep.updated_at) : null;
        return Math.max(0, ((end ? end.getTime() : now) - start.getTime()) / 1000);
    }

    /**
     * Throughput and ETA, on one basis while running and once finished: the
     * progress endpoint's requests_per_second (backtests run on the platform,
     * completed + failed, per second of active, unpaused time) and its
     * eta_seconds. Only when they are null or missing (an older backend) are
     * they estimated here from the wall-clock time since started_at. The
     * backend ETA counts down from when it was fetched. No rate is shown
     * before the first result, for a sweep shorter than a second, or when
     * every candidate came from the cache (nothing ran on the platform).
     */
    static rateAndEta(sweep, counts, progress = null, now = Date.now()) {
        const elapsed = QueueUI.elapsedSeconds(sweep, now);
        const active = ACTIVE_STATUSES.includes(sweep.status);
        const p = progress || {};
        const given = (v) => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));

        let rate = null;
        let eta = null;
        const ran = Number.isFinite(counts.completed) ? counts.completed + (counts.failed || 0) : counts.done;
        const timed = elapsed !== null && elapsed >= 1;
        const local = timed && counts.done > 0 ? counts.done / elapsed : null;
        if (given(p.requests_per_second) && Number(p.requests_per_second) > 0 && ran > 0) {
            rate = Number(p.requests_per_second);
        } else if (timed && ran > 0) {
            // No backend rate (older backend, or 0 while backtests did run, as a
            // genetic sweep's progress can report): the same basis, measured here.
            rate = ran / elapsed;
        }
        if (!timed) rate = null;
        if (active) {
            if (given(p.eta_seconds)) {
                const since = Number.isFinite(p.fetchedAt) ? Math.max(0, (now - p.fetchedAt) / 1000) : 0;
                eta = Math.max(0, Number(p.eta_seconds) - (sweep.status === 'paused' ? 0 : since));
            } else if (local !== null) {
                eta = Math.max(0, counts.total - counts.done) / local;
            }
        }
        return { elapsed, rate, eta };
    }

    renderLoadError(error) {
        const container = document.getElementById('sweepList');
        if (!this.sweeps.length) {
            container.innerHTML = `<p class="queue-error">Could not load the queue: ${this.escape(error.message)}</p>`;
        }
    }

    renderSweeps() {
        const container = document.getElementById('sweepList');
        if (!this.sweeps.length) {
            container.innerHTML = '<p class="empty-note">No sweeps yet. Build one in the Sweep Builder above.</p>';
            this.fitList();
            return;
        }
        // Finished sweeps go in a collapsible list under the active ones (open
        // by default; the choice is kept across refreshes).
        const active = this.sweeps.filter(s => !TERMINAL_STATUSES.includes(s.status));
        const finished = this.sweeps.filter(s => TERMINAL_STATUSES.includes(s.status));
        const details = container.querySelector('details.finished-sweeps');
        if (details) this._finishedOpen = details.open;
        const open = this._finishedOpen !== false;
        // The focus of a keyboard user and the list's scroll position survive
        // the refresh (every poll and every sweep event re-renders the list).
        const focus = this.focusInList();
        const anchor = this.scrollAnchor(container);
        container.innerHTML = active.map(s => this.cardHtml(s)).join('')
            + (finished.length
                ? `<details class="finished-sweeps"${open ? ' open' : ''}><summary>Finished sweeps (${finished.length.toLocaleString()}): `
                    + 'completed, failed or cancelled</summary>'
                    + `${finished.map(s => this.cardHtml(s)).join('')}</details>`
                : '');
        const box = container.querySelector('details.finished-sweeps');
        if (box) {
            box.addEventListener('toggle', () => {
                this._finishedOpen = box.open;
                this.fitList();
            });
        }
        this.restoreScroll(container, anchor);
        this.restoreFocus(focus);
        this.fitList();
    }

    cardHtml(sweep) {
        const e = (v) => this.escape(v);
        const id = Number(sweep.id);
        const status = String(sweep.status || '');
        const c = QueueUI.counts(sweep, this.progress[id]);
        const active = ACTIVE_STATUSES.includes(status);
        const pct = c.total > 0 ? Math.min(100, Math.round((c.done / c.total) * 100)) : (status === 'completed' ? 100 : 0);
        const inFlight = status === 'running' && c.done < c.total;
        // total_combinations is the planned trial budget; once the batch
        // completes, the number of candidates actually processed.
        const totalTitle = status === 'completed'
            ? 'Candidates the sweep processed (completed + cached + failed)'
            : 'Processed of the planned backtests (the trial budget); an optimizer can finish early';
        const n = (v) => fmt.count(v);
        const allCached = status === 'completed' && c.total > 0 && c.skipped === c.total && c.completed === 0 && c.failed === 0;
        const names = this.strategyNames(sweep);
        const objectives = this.objectivesOf(sweep);
        const objText = objectives.length
            ? objectives.map(o => QueueUI.objectiveText(o.metric, o.direction)).join(', ')
            : fmt.DASH;
        const source = sweep.data_source
            ? `<span class="source-badge source-${e(sweep.data_source)}" title="Data source of this sweep's backtests">${e(sweep.data_source)}</span>`
            : '';
        const isPareto = sweep.sweep_mode === 'pareto';
        const hasFailures = status === 'failed' || c.failed > 0;
        const bestScore = sweep.best_score != null && objectives.length
            ? `<span class="sweep-best-score">(${e(metricCatalog.label(objectives[0].metric))} ${e(metricCatalog.format(objectives[0].metric, sweep.best_score))})</span>`
            : '';
        const best = sweep.best_run_id != null && Number.isInteger(Number(sweep.best_run_id))
            ? `<span class="sweep-best-run"><button class="btn btn-sm btn-link" type="button" data-action="best" data-id="${id}" data-run="${Number(sweep.best_run_id)}">best run #${Number(sweep.best_run_id)}</button>${bestScore}</span>`
            : '';
        const paretoSize = sweep.pareto_size != null
            ? `<span>Pareto front: <strong>${fmt.count(sweep.pareto_size)}</strong> ${Number(sweep.pareto_size) === 1 ? 'run' : 'runs'}</span>` : '';
        const settings = this.settingsText(sweep);
        const windowLine = this.windowHtml(sweep);
        const revealed = !!(this._revealed && this._revealed.batch === String(id) && Date.now() < this._revealed.until);

        const buttons = [];
        if (status === 'running') buttons.push(`<button class="btn btn-sm" type="button" data-action="pause" data-id="${id}">Pause</button>`);
        if (status === 'paused') buttons.push(`<button class="btn btn-sm" type="button" data-action="resume" data-id="${id}">Resume</button>`);
        // A sweep a server stop interrupted (not one cancelled by a person):
        // continue the same batch from where it stopped.
        // A sweep the server stopped mid-run: flagged (this server's stops), or
        // an older batch whose message says so. A person-cancelled sweep says
        // nothing of the sort and is not offered.
        const resumable = !active && QueueUI.isResumable(sweep);
        if (resumable) {
            buttons.push(`<button class="btn btn-sm" type="button" data-action="restart" data-id="${id}" `
                + `title="Continue this sweep from where the server stopped: the candidates already backtested are reused from the cache">Resume</button>`);
        }
        if (active) buttons.push(`<button class="btn btn-sm btn-danger" type="button" data-action="cancel" data-id="${id}">Cancel</button>`);
        buttons.push(`<button class="btn btn-sm" type="button" data-action="runs" data-id="${id}" title="Show this sweep's runs in Results">View runs</button>`);
        if (isPareto) buttons.push(`<button class="btn btn-sm" type="button" data-action="pareto" data-id="${id}" title="Plot this sweep's Pareto front in Results">View Pareto</button>`);
        if (hasFailures) buttons.push(`<button class="btn btn-sm" type="button" data-action="errors" data-id="${id}" title="List the failed runs of this sweep">Errors (${fmt.count(c.failed)})</button>`);
        if (!active) buttons.push(`<button class="btn btn-sm btn-danger" type="button" data-action="delete" data-id="${id}" title="Delete this sweep and the runs only it uses (runs shared with other sweeps are kept)">Delete</button>`);

        return `
            <article class="strategy-card sweep-card${revealed ? ' is-revealed' : ''}" data-batch="${id}" aria-label="Sweep ${id}">
                <div class="sweep-card-head">
                    <h4 title="${e(sweep.name)}">${e(sweep.name)}</h4>
                    <span class="sweep-id">#${id}</span>
                    <span class="status-badge status-${e(status)}">${e(status)}</span>
                    ${source}
                </div>
                <p class="sweep-meta">
                    <span title="${e(QueueUI.modeOptionText(sweep.sweep_mode))}">Mode: <strong>${e(QueueUI.modeLabel(sweep.sweep_mode))}</strong></span>
                    <span title="${e(objText)}">Objective${objectives.length > 1 ? 's' : ''}: ${e(objText)}</span>
                    <span title="${e(names.join('\n'))}">Strategies: ${names.length}${names.length === 1 ? ` (${e(names[0])})` : ''}</span>
                    ${this.budgetHtml(sweep)}
                    ${this.entryWindowHtml(sweep)}
                    <span>Concurrency: ${sweep.concurrency != null ? e(sweep.concurrency) : fmt.DASH}</span>
                </p>
                ${settings ? `<p class="sweep-meta sweep-settings" title="Resolved optimizer settings stored with the sweep (seeds included, so it can be reproduced)">${e(settings)}</p>` : ''}
                ${windowLine}
                <div class="sweep-progress${inFlight ? ' sweep-progress-live' : ''}" role="progressbar"
                     aria-label="Sweep ${id} progress" aria-valuemin="0" aria-valuemax="${c.total}" aria-valuenow="${c.done}">
                    <div class="sweep-progress-bar${status === 'cancelled' ? ' is-cancelled' : (status === 'failed' ? ' is-failed' : (pct >= 100 || status === 'completed' ? ' is-done' : ''))}" style="width:${pct}%"></div>
                </div>
                <p class="sweep-counts">
                    <span title="${e(totalTitle)}">Progress: <strong>${n(c.done)}/${n(c.total)}</strong> processed (${pct}%)</span>
                    <span>Completed: ${n(c.completed)}</span>
                    <span title="Combinations already backtested with the same code: the stored result is reused, nothing is re-run">Skipped (cached): ${n(c.skipped)}</span>
                    <span class="${c.failed ? 'count-failed' : ''}">Failed: ${n(c.failed)}</span>
                    ${inFlight ? '<span class="in-flight">backtests in progress on the platform</span>' : ''}
                </p>
                <p class="sweep-timing" data-timing="${id}">${this.timingHtml(sweep, c)}</p>
                ${best || paretoSize ? `<p class="sweep-best">${best} ${paretoSize}</p>` : ''}
                ${allCached ? `<p class="sweep-cached-note">Every combination was already backtested, so no new backtests ran: the ${n(c.skipped)} stored result${c.skipped === 1 ? ' is' : 's are'} reused. Tick "Overwrite existing runs" in the Sweep Builder to run them again.</p>` : ''}
                ${sweep.error_message ? `<p class="queue-error">Sweep error: ${e(QueueUI.errorWords(sweep.error_message))}</p>` : ''}
                ${resumable ? `<p class="sweep-resume-note">The server stopped during this sweep. Resume it to continue the same search: `
                    + `${n(c.done)} of ${n(c.total)} candidates are already stored and are reused from the cache.</p>` : ''}
                <div class="queue-controls">${buttons.join('')}</div>
            </article>
        `;
    }

    timingHtml(sweep, counts) {
        const parts = [];
        const started = fmt.parseTime(sweep.started_at);
        const created = fmt.parseTime(sweep.created_at);
        const { elapsed, rate, eta } = QueueUI.rateAndEta(sweep, counts, this.progressOf(sweep));
        if (started) {
            parts.push(`Started ${fmt.time(started)}`);
        } else if (created) {
            parts.push(`Queued ${fmt.time(created)}`);
        }
        if (TERMINAL_STATUSES.includes(sweep.status)) {
            const ended = fmt.parseTime(sweep.completed_at || sweep.updated_at);
            if (ended) parts.push(`Ended ${fmt.time(ended)}`);
            if (elapsed !== null) parts.push(`Duration ${fmt.duration(elapsed)}`);
        } else if (elapsed !== null) {
            parts.push(`Elapsed ${fmt.duration(elapsed)}`);
        }
        if (rate !== null) {
            parts.push(`Rate ${rate >= 1 ? rate.toFixed(2) : rate.toPrecision(2)} runs/s (${(rate * 60).toFixed(1)}/min)`);
        }
        if (ACTIVE_STATUSES.includes(sweep.status)) {
            if (sweep.status === 'paused') parts.push('ETA paused');
            else if (eta !== null) parts.push(`ETA ${fmt.duration(eta)}`);
            else if (sweep.status === 'running') parts.push('ETA after the first result');
        }
        const rateTitle = 'Backtests run on the platform (completed + failed) per second of active, unpaused time; '
            + 'cache hits are not counted.';
        return parts.map(p => (p.startsWith('Rate ')
            ? `<span title="${this.escape(rateTitle)}">${this.escape(p)}</span>`
            : `<span>${this.escape(p)}</span>`)).join('');
    }

    /** Update the elapsed / ETA text of active cards between refreshes. */
    tick() {
        this.sweeps.forEach((s) => {
            if (!ACTIVE_STATUSES.includes(s.status)) return;
            const el = document.querySelector(`[data-timing="${Number(s.id)}"]`);
            if (el) el.innerHTML = this.timingHtml(s, QueueUI.counts(s, this.progress[s.id]));
        });
    }

    updateStats() {
        this.updateBulkControls();
        const container = document.getElementById('queueStats');
        const by = (st) => this.sweeps.filter(s => s.status === st).length;
        const stats = [
            ['Total sweeps', this.sweeps.length],
            ['Running', by('running')],
            ['Queued', by('queued')],
            ['Paused', by('paused')],
            ['Completed', by('completed')],
            ['Failed', by('failed')],
            ['Cancelled', by('cancelled')],
        ];
        container.innerHTML = stats.map(([label, value]) => `
            <div class="stat-card">
                <div class="stat-value">${fmt.count(value)}</div>
                <div class="stat-label">${label}</div>
            </div>`).join('');

        // The top bar covers the active sweeps only and says so.
        const active = this.sweeps.filter(s => ACTIVE_STATUSES.includes(s.status));
        const wrap = document.getElementById('activeProgress');
        const bar = document.getElementById('progressBar');
        const label = document.getElementById('activeProgressLabel');
        const container2 = document.getElementById('progressContainer');
        if (!wrap || !bar) return;
        if (!active.length) {
            wrap.hidden = true;
            bar.style.width = '0%';
            return;
        }
        let done = 0;
        let total = 0;
        active.forEach((s) => {
            const c = QueueUI.counts(s, this.progress[s.id]);
            done += c.done;
            total += c.total;
        });
        const pct = total > 0 ? Math.min(100, (done / total) * 100) : 0;
        wrap.hidden = false;
        bar.style.width = `${pct}%`;
        if (container2) container2.setAttribute('aria-valuenow', String(Math.round(pct)));
        if (label) {
            label.textContent = `Active sweeps (${active.length.toLocaleString()}): ${done.toLocaleString()}/${total.toLocaleString()} processed (${Math.round(pct)}%)`;
        }
    }

    /**
     * Pause / resume / restart / cancel one batch. The card shows what the
     * backend answered (409 = not possible in the current state, with its reason).
     */
    async controlSweep(batchId, action) {
        if (action === 'cancel') {
            // Cancelling cannot be undone (pause and resume stay one click).
            const sweep = this.sweeps.find(s => s.id === batchId);
            const c = sweep ? QueueUI.counts(sweep, this.progress[batchId]) : null;
            const label = sweep ? `sweep #${batchId} "${sweep.name}"` : `sweep #${batchId}`;
            const done = c ? ` ${c.done.toLocaleString()} of ${c.total.toLocaleString()} runs are done; the runs stored so far are kept.` : '';
            if (!(await alertModal.confirm('Cancel Sweep', `Cancel ${label}?${done} This cannot be undone.`,
                { danger: true, okLabel: 'Cancel sweep', cancelLabel: 'Keep running' }))) {
                return;
            }
        }
        try {
            const res = await api.controlSweep(batchId, action);
            const status = res && (res.status || (res.batch && res.batch.status));
            const sweep = this.sweeps.find(s => s.id === batchId);
            if (sweep && typeof status === 'string') sweep.status = status;
        } catch (error) {
            const title = error.status === 409
                ? `Cannot ${action} sweep #${batchId}`
                : `${action[0].toUpperCase()}${action.slice(1)} sweep #${batchId} failed`;
            alertModal.show(title, error.message);
        } finally {
            await this.loadSweeps();
        }
    }

    /**
     * The sweeps a bulk action applies to. The backend allows pause only for
     * a running sweep (running -> paused) and resume only for a paused one;
     * cancel works on every active sweep (queued, running, paused).
     */
    static BULK_ELIGIBLE = {
        pause: ['running'],
        resume: ['paused'],
        cancel: ACTIVE_STATUSES,
        restart: TERMINAL_STATUSES,
    };

    bulkTargets(action) {
        if (action === 'restart') return this.sweeps.filter(s => QueueUI.isResumable(s));
        const eligible = QueueUI.BULK_ELIGIBLE[action] || [];
        return this.sweeps.filter(s => eligible.includes(s.status));
    }

    /** Pause / Resume / Resume Interrupted / Cancel All, enabled per matching sweep. */
    updateBulkControls() {
        const what = {
            pause: 'running', resume: 'paused', cancel: 'queued, running or paused',
            restart: 'interrupted (stopped by the server)',
        };
        [['pauseBtn', 'pause'], ['resumeBtn', 'resume'], ['resumeInterruptedBtn', 'restart'],
            ['cancelBtn', 'cancel']].forEach(([id, action]) => {
            const btn = document.getElementById(id);
            if (!btn) return;
            const n = this.bulkTargets(action).length;
            btn.disabled = n === 0;
            const verb = action === 'restart' ? 'Resume' : action[0].toUpperCase() + action.slice(1);
            btn.title = n
                ? `${verb} ${n.toLocaleString()} ${what[action]} sweep${n === 1 ? '' : 's'}`
                : `No ${what[action]} sweeps`;
        });
        const del = document.getElementById('deleteAllSweepsBtn');
        if (del) {
            const n = this.sweeps.filter(s => TERMINAL_STATUSES.includes(s.status)).length;
            del.disabled = n === 0;
            del.title = n
                ? `Delete ${n.toLocaleString()} finished sweep${n === 1 ? '' : 's'} (completed, failed or cancelled) and the runs only they use`
                : 'No finished sweeps to delete';
        }
    }

    async controlAllSweeps(action) {
        const targets = this.bulkTargets(action);

        if (targets.length === 0) {
            const what = {
                pause: 'running', resume: 'paused', cancel: 'active', restart: 'interrupted',
            }[action] || 'active';
            alertModal.show('Queue', `No ${what} sweeps to ${action}.`);
            return;
        }

        const verb = action === 'restart' ? 'Resume' : `${action[0].toUpperCase()}${action.slice(1)}`;
        let message = `${verb} ${targets.length.toLocaleString()} sweep${targets.length === 1 ? '' : 's'}?`;
        if (action === 'restart') {
            message += ' Each one continues from where the server stopped: the candidates already backtested '
                + 'are reused from the cache, so only the remaining ones run.';
        }
        if (action === 'pause') {
            // Only a running sweep can pause; queued ones wait their turn as they are.
            const queued = this.sweeps.filter(s => s.status === 'queued').length;
            if (queued) {
                message += ` ${queued.toLocaleString()} queued sweep${queued === 1 ? ' is' : 's are'} left queued `
                    + '(only a running sweep can be paused; cancel a queued sweep to drop it).';
            }
        }
        if (!(await alertModal.confirm(`Confirm ${action}`, message,
            { danger: action === 'cancel', okLabel: verb }))) {
            return;
        }

        const results = await Promise.allSettled(targets.map(s => api.controlSweep(s.id, action)));
        const failures = results
            .map((r, i) => (r.status === 'rejected' ? `#${targets[i].id} ${targets[i].name}: ${r.reason && r.reason.message}` : null))
            .filter(Boolean);
        await this.loadSweeps();
        if (failures.length) {
            alertModal.show(`${failures.length} of ${targets.length} sweep${targets.length === 1 ? '' : 's'} could not ${action}`, failures.join('\n'));
        }
    }

    /** Failed runs of a batch (GET /api/runs?batch_id=&status=failed) in a dialog. */
    async showErrors(batchId) {
        const sweep = this.sweeps.find(s => s.id === batchId);
        const title = `Failed runs of sweep #${batchId}${sweep ? ` (${sweep.name})` : ''}`;
        let response;
        try {
            response = await api.listRuns({ batch_id: batchId, status: 'failed', limit: 200, offset: 0 });
        } catch (error) {
            alertModal.show(title, `Could not load the failed runs: ${error.message}`);
            return;
        }
        // The server decides batch membership (CONTRACT.md): a member run can
        // carry the batch_id of the batch that first produced it (a cached or
        // re-run candidate), so the rows are not filtered again here.
        const runs = (response && response.runs) || [];
        const total = response && Number.isFinite(Number(response.total)) ? Number(response.total) : runs.length;

        const content = document.getElementById('infoModalContent');
        document.getElementById('infoModalTitle').textContent = title;
        content.innerHTML = '';

        if (sweep && sweep.error_message) {
            const p = document.createElement('p');
            p.className = 'run-error-detail';
            p.textContent = `Sweep error: ${QueueUI.errorWords(sweep.error_message)}`;
            content.appendChild(p);
        }
        if (!runs.length) {
            const p = document.createElement('p');
            p.className = 'empty-note';
            p.textContent = 'No failed runs are recorded for this sweep.';
            content.appendChild(p);
        } else {
            const note = document.createElement('p');
            note.textContent = total > runs.length
                ? `Showing ${runs.length} of ${total} failed runs.`
                : `${total} failed run${total === 1 ? '' : 's'}.`;
            content.appendChild(note);
            const list = document.createElement('ol');
            list.className = 'error-list';
            runs.forEach((run) => {
                const li = document.createElement('li');
                const head = document.createElement('div');
                head.className = 'error-list-head';
                const open = document.createElement('button');
                open.type = 'button';
                open.className = 'btn btn-sm';
                open.textContent = `Run #${Number(run.id)}`;
                open.addEventListener('click', () => this.openRun(Number(run.id)));
                const sid = document.createElement('span');
                sid.className = 'error-list-strategy';
                sid.textContent = QueueUI.strategyWho(run.strategy_id);
                head.append(open, sid);
                const msg = document.createElement('pre');
                msg.className = 'error-list-msg';
                msg.textContent = QueueUI.errorWords(run.error_message || run.last_error) || 'No error message recorded.';
                li.append(head, msg);
                list.appendChild(li);
            });
            content.appendChild(list);
        }
        const actions = document.createElement('div');
        actions.className = 'alert-modal-actions';
        const toResults = document.createElement('button');
        toResults.type = 'button';
        toResults.className = 'btn';
        toResults.textContent = 'Show in Results';
        toResults.addEventListener('click', () => {
            modalManager.close('infoModal');
            this.showInResults(batchId, { status: 'failed' });
        });
        actions.appendChild(toResults);
        content.appendChild(actions);
        modalManager.open('infoModal');
    }

    openRun(runId) {
        if (!Number.isInteger(runId)) return;
        document.dispatchEvent(new CustomEvent('results:open-run', { detail: { runId } }));
    }

    showInResults(batchId, { pareto = false, status = '' } = {}) {
        const sweep = this.sweeps.find(s => s.id === batchId) || null;
        document.dispatchEvent(new CustomEvent('results:show', {
            detail: { batchId, pareto, status, sweep, objectives: sweep ? this.objectivesOf(sweep) : [] },
        }));
    }

    async deleteSweep(batchId) {
        const sweep = this.sweeps.find(s => s.id === batchId);
        const label = sweep ? `"${sweep.name}" (#${batchId})` : `sweep #${batchId}`;

        if (sweep && ACTIVE_STATUSES.includes(sweep.status)) {
            alertModal.show('Delete Sweep', `${label} is ${sweep.status}. Cancel it first, then delete it.`);
            return;
        }

        if (!(await alertModal.confirm('Delete Sweep',
            `Delete ${label}? Backtest runs used only by this sweep are deleted; runs other sweeps also use `
            + '(cached results they share) are kept for them. This cannot be undone.',
            { danger: true, okLabel: 'Delete' }))) {
            return;
        }

        try {
            await api.deleteSweep(batchId);
        } catch (error) {
            alertModal.show('Delete Sweep Failed', error.message);
        }
        await this.loadSweeps();
        document.dispatchEvent(new CustomEvent('runs:changed', { detail: { batchIds: [batchId], deleted: [batchId] } }));
    }

    async deleteAllCompleted() {
        // Paused sweeps are still active (they can be resumed and keep their task).
        const deletable = this.sweeps.filter(s => TERMINAL_STATUSES.includes(s.status));
        if (deletable.length === 0) {
            alertModal.show('Delete Sweeps', 'No finished sweeps to delete (completed, failed or cancelled).');
            return;
        }
        if (!(await alertModal.confirm('Delete Sweeps',
            `Delete ${deletable.length.toLocaleString()} finished sweep${deletable.length === 1 ? '' : 's'} (completed, failed or cancelled)? Backtest runs used only by `
            + 'these sweeps are deleted; runs other sweeps also use are kept for them. This cannot be undone.',
            { danger: true, okLabel: 'Delete' }))) {
            return;
        }
        const failures = [];
        for (const sweep of deletable) {
            try {
                await api.deleteSweep(sweep.id);
            } catch (error) {
                failures.push(`#${sweep.id} ${sweep.name}: ${error.message}`);
            }
        }
        await this.loadSweeps();
        document.dispatchEvent(new CustomEvent('runs:changed', {
            detail: { batchIds: deletable.map(s => s.id), deleted: deletable.map(s => s.id) },
        }));
        if (failures.length) alertModal.show('Some sweeps were not deleted', failures.join('\n'));
    }
}

const queueUI = new QueueUI();