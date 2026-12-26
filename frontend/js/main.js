/**
 * Main application initialization, the sweep form and the header health chip.
 */

document.addEventListener('DOMContentLoaded', async () => {
    // Health is fetched in parallel with the session check.
    const healthPromise = api.health().catch((error) => ({ __error: error }));

    alertModal.init();
    await authUI.init();

    // Show main app panels only when logged in; otherwise keep login prompt visible.
    if (authUI.isLoggedIn) {
        authUI.showMainApp();
    } else {
        authUI.showLoginPanel();
    }

    // Initialize UI components; a failing one must not block the others.
    const steps = [
        ['Strategy library', () => strategyUI.init()],
        ['Metric catalog', () => metricCatalog.load()],
        ['Sweep defaults', () => sweepForm.loadDefaults()],
        ['Sweep form', () => sweepForm.init()],
        ['Queue', () => queueUI.init()],
        ['Results', () => resultsUI.init()],
    ];
    for (const [name, step] of steps) {
        try {
            await step();
        } catch (error) {
            console.error(`${name} failed to initialise:`, error);
        }
    }

    applyHealth(await healthPromise);
    setInterval(refreshHealth, 60000);
    // A (re)connected socket means the backend answers again: the header chip
    // follows at once instead of at the next 60 s poll (and a lost socket
    // re-checks, so an outage shows without waiting for the poll either).
    sweepEvents.on((message) => {
        if (message.type === 'connected' || message.type === 'disconnected') refreshHealth();
    });
    // Live sweep events (polling stays the fallback).
    sweepEvents.start();
});

let healthSeq = 0;

/** Re-check GET /api/health; only the newest answer is shown (checks can overlap). */
async function refreshHealth() {
    const seq = ++healthSeq;
    let health;
    try {
        health = await api.health();
    } catch (error) {
        health = { __error: error };
    }
    if (seq === healthSeq) applyHealth(health);
}

/**
 * Header chip from GET /api/health: mock / platform reachable / unreachable.
 * Mock mode is surfaced loudly: its metrics are synthetic.
 */
function applyHealth(health) {
    const chip = document.getElementById('apiStatus');
    const banner = document.getElementById('mockBanner');
    if (!health || health.__error) {
        if (chip) {
            chip.className = 'api-chip api-down';
            chip.textContent = 'Backend unreachable';
            chip.title = `The backtester backend did not answer /api/health: ${health && health.__error ? health.__error.message : 'no answer'}`;
        }
        authUI.setHealth(null);
        return;
    }
    const mock = health.mode === 'mock';
    if (banner) banner.style.display = mock ? 'block' : 'none';
    // The banner moves the library down: its scroll region is fitted again.
    if (typeof strategyUI.fitLibraryList === 'function') strategyUI.fitLibraryList();
    strategyUI.setDataSource(health.mode);
    authUI.setHealth(health);
    if (!chip) return;
    if (mock) {
        chip.className = 'api-chip api-mock';
        chip.textContent = 'Mock API';
        chip.title = 'Offline mock client: backtests are simulated and every result is synthetic.';
    } else if (health.api_reachable === true) {
        chip.className = 'api-chip api-up';
        chip.textContent = 'Platform reachable';
        chip.title = 'api.0dtespx.com answered the last health check.';
    } else if (health.api_reachable === false) {
        chip.className = 'api-chip api-down';
        chip.textContent = 'Platform unreachable';
        chip.title = 'api.0dtespx.com did not answer the last health check; sweeps will fail until it does.';
    } else {
        chip.className = 'api-chip api-unknown';
        chip.textContent = 'Platform status unknown';
        chip.title = 'The backend did not report api_reachable.';
    }
    if (typeof health.authenticated === 'boolean') {
        chip.title += health.authenticated
            ? ' The backend holds a platform session.'
            : ' The backend has no platform session: log in before starting a sweep.';
    }
    chip.title += ` Checked ${fmt.time(new Date())}.`;
}

/**
 * The sweep form: mode, objectives (from GET /api/metrics), optimizer
 * settings and the payload sent to POST /api/sweeps (CONTRACT.md).
 */
const sweepForm = {
    MAX_OBJECTIVES: 4,

    /**
     * Server defaults (GET /api/settings/defaults). Used until it answers, or
     * when it cannot: one backtest at a time (the platform is a shared queue
     * and the backend honours concurrency) and the backend's 10 % sampling budget.
     */
    defaults: { default_concurrency: 1, default_budget_pct: 10, source: 'built-in' },

    async loadDefaults() {
        try {
            const res = await api.getSettingsDefaults();
            if (res && typeof res === 'object') {
                const c = Number(res.default_concurrency);
                const b = Number(res.default_budget_pct);
                this.defaults = {
                    default_concurrency: Number.isInteger(c) && c >= 1 && c <= 16 ? c : this.defaults.default_concurrency,
                    default_budget_pct: Number.isFinite(b) && b >= 0.1 && b <= 100 ? b : this.defaults.default_budget_pct,
                    source: 'server',
                };
            }
        } catch (error) {
            void error;  // built-in defaults stay (older backend)
        }
        return this.defaults;
    },

    /**
     * Budget the form proposes for a mode: grid runs the full grid (100 %),
     * the sampling modes the server's default_budget_pct (when no n_trials
     * is given, the backend samples that share of the space).
     */
    defaultBudget(mode) {
        return mode === 'grid' ? 100 : this.defaults.default_budget_pct;
    },

    /** Prefill concurrency and budget; a value the user typed is kept. */
    applyDefaults() {
        const conc = document.getElementById('concurrency');
        if (conc && !conc.dataset.userSet) conc.value = String(this.defaults.default_concurrency);
        const budget = document.getElementById('budgetPct');
        if (budget && !budget.dataset.userSet) budget.value = String(this.defaultBudget(this.mode()));
        const hint = document.getElementById('budgetHint');
        if (hint) {
            const pct = this.defaults.default_budget_pct;
            hint.textContent = {
                grid: 'Grid default: 100 % (the full grid). Lower it to evaluate a random sample.',
                optuna: `Default ${pct} % of the search space (server setting); used when Trials (n_trials) is empty.`,
                pareto: `Default ${pct} % of the search space (server setting); used when Trials (n_trials) is empty.`,
                genetic: `Default ${pct} % of the search space (server setting); population size \u00d7 generations caps it when both are set.`,
            }[this.mode()] || `Default ${pct} % of the search space (server setting).`;
        }
        const concHint = document.getElementById('concurrencyHint');
        if (concHint) {
            concHint.textContent = `Server default ${this.defaults.default_concurrency}`
                + `${this.defaults.source === 'server' ? '' : ' (built-in; /api/settings/defaults did not answer)'}.`
                + ' Counted per sweep, across all selected strategies: every concurrent backtest is a parallel platform preview.';
        }
    },

    init() {
        this.form = document.getElementById('sweepForm');
        this.modeEl = document.getElementById('sweepMode');
        this.rowsEl = document.getElementById('objectiveRows');
        this.addBtn = document.getElementById('addObjectiveBtn');
        if (!this.form || this.form.dataset.ready) return;
        this.form.dataset.ready = '1';

        ['concurrency', 'budgetPct'].forEach((id) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.addEventListener('input', () => {
                el.dataset.userSet = '1';
                // Checked as typed, with the same rules Start applies.
                this.settingsErrors();
                strategyUI.updateTotalCombinations();
            });
        });
        this.applyDefaults();

        this.addRow('total_pnl');
        this.addBtn.addEventListener('click', () => {
            const used = new Set(this.objectives().map(o => o.metric));
            const next = metricCatalog.objectives().find(m => !used.has(m.key));
            this.addRow(next ? next.key : null);
            this.syncMode();
        });
        this.modeEl.addEventListener('change', () => {
            this.applyDefaults();
            this.syncMode();
        });
        this.form.querySelectorAll('[data-knob]').forEach((el) => {
            el.addEventListener('input', () => strategyUI.updateTotalCombinations());
        });
        const overwrite = document.getElementById('overwriteExisting');
        if (overwrite) overwrite.addEventListener('change', () => strategyUI.updateTotalCombinations());
        this.form.addEventListener('submit', (e) => {
            e.preventDefault();
            this.submit();
        });
        this.syncMode();
        strategyUI.updateTotalCombinations();
        // The backtest window note under Start Sweep: the newest window seen
        // for this data source, asked again when stored runs change.
        this.renderWindowNote();
        if (typeof latestWindows !== 'undefined') {
            latestWindows.on(() => this.renderWindowNote());
            latestWindows.load();
            document.addEventListener('cache:changed', () => latestWindows.refresh());
        }
    },

    /**
     * #sweepWindowNote: every backtest runs over the platform's full history
     * (the window grows by one session each trading day); the newest window
     * a stored run reported, with its session count and slippage.
     */
    renderWindowNote() {
        const el = document.getElementById('sweepWindowNote');
        if (!el) return;
        const seen = typeof latestWindows !== 'undefined' ? latestWindows.get() : null;
        const label = (seen && seen.window_label) || 'all trading sessions';
        let text = `Backtests run over the platform's full history (${label}), which grows by one session `
            + 'each trading day.';
        if (seen && windowFmt.known(seen)) {
            const slip = seen.slippage_setting !== null && seen.slippage_setting !== undefined && seen.slippage_setting !== ''
                ? ` \u00b7 slippage ${windowFmt.slippage(seen.slippage_setting)}` : '';
            text += ` Newest window seen: ${windowFmt.text(seen)}${slip}.`;
            const older = fmt.num(seen.runs_before_latest) || 0;
            if (older > 0) {
                text += ` ${fmt.plural(older, 'stored run')} ${older === 1 ? 'ends' : 'end'} earlier (fewer sessions).`;
            }
            el.title = seen.run_id ? `As reported with run #${seen.run_id}.` : '';
        } else if (seen) {
            text += ' No completed backtest has reported its window yet.';
            el.removeAttribute('title');
        } else {
            el.removeAttribute('title');
        }
        el.textContent = text;
    },

    mode() {
        return this.modeEl ? this.modeEl.value : 'grid';
    },

    /** Objective metric select with every objective-capable metric. */
    metricSelect(value, index) {
        const sel = document.createElement('select');
        sel.className = 'objective-metric';
        if (index === 0) sel.id = 'objectiveMetric';
        sel.setAttribute('aria-label', `Objective ${index + 1} metric`);
        const options = metricCatalog.objectives();
        options.forEach((m) => {
            const opt = document.createElement('option');
            opt.value = m.key;
            opt.textContent = metricCatalog.axisLabel(m.key);
            sel.appendChild(opt);
        });
        if (value && !options.some(m => m.key === value)) {
            const opt = document.createElement('option');
            opt.value = value;
            opt.textContent = `${value} (not in the metric catalog)`;
            sel.appendChild(opt);
        }
        sel.value = value || (options[0] && options[0].key) || '';
        return sel;
    },

    directionSelect(metric, index) {
        const sel = document.createElement('select');
        sel.className = 'objective-direction';
        if (index === 0) sel.id = 'objectiveDirection';
        sel.setAttribute('aria-label', `Objective ${index + 1} direction`);
        [['maximize', 'Maximize'], ['minimize', 'Minimize']].forEach(([v, t]) => {
            const opt = document.createElement('option');
            opt.value = v;
            opt.textContent = t;
            sel.appendChild(opt);
        });
        sel.value = metricCatalog.direction(metric);
        return sel;
    },

    addRow(metric) {
        const index = this.rowsEl.children.length;
        if (index >= this.MAX_OBJECTIVES) return;
        const row = document.createElement('div');
        row.className = 'objective-row';
        const metricSel = this.metricSelect(metric, index);
        const dirSel = this.directionSelect(metricSel.value, index);
        // A newly picked metric takes its catalog direction (the user can flip it).
        metricSel.addEventListener('change', () => {
            dirSel.value = metricCatalog.direction(metricSel.value);
            this.validateObjectives();
            strategyUI.updateTotalCombinations();
        });
        dirSel.addEventListener('change', () => {
            this.validateObjectives();
            strategyUI.updateTotalCombinations();
        });
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn btn-sm btn-secondary objective-remove';
        remove.textContent = 'Remove';
        remove.setAttribute('aria-label', `Remove objective ${index + 1}`);
        remove.addEventListener('click', () => {
            row.remove();
            this.renumber();
            this.syncMode();
        });
        row.append(metricSel, dirSel, remove);
        this.rowsEl.appendChild(row);
    },

    renumber() {
        [...this.rowsEl.children].forEach((row, i) => {
            const m = row.querySelector('.objective-metric');
            const d = row.querySelector('.objective-direction');
            const r = row.querySelector('.objective-remove');
            m.id = i === 0 ? 'objectiveMetric' : '';
            d.id = i === 0 ? 'objectiveDirection' : '';
            m.setAttribute('aria-label', `Objective ${i + 1} metric`);
            d.setAttribute('aria-label', `Objective ${i + 1} direction`);
            r.setAttribute('aria-label', `Remove objective ${i + 1}`);
        });
    },

    objectives() {
        return [...this.rowsEl.querySelectorAll('.objective-row')].map(row => ({
            metric: row.querySelector('.objective-metric').value,
            direction: row.querySelector('.objective-direction').value,
        }));
    },

    /** Show the objective rows / optimizer fieldsets the current mode uses. */
    syncMode() {
        const mode = this.mode();
        const pareto = mode === 'pareto';
        if (pareto) {
            // Pareto needs two objectives: offer a visible, editable second one.
            while (this.rowsEl.children.length < 2) {
                const used = new Set(this.objectives().map(o => o.metric));
                const pick = ['max_drawdown_pct', 'max_drawdown', 'sharpe_ratio']
                    .find(k => metricCatalog.has(k) && !used.has(k))
                    || (metricCatalog.objectives().find(m => !used.has(m.key)) || {}).key;
                this.addRow(pick || null);
            }
        } else {
            while (this.rowsEl.children.length > 1) this.rowsEl.lastElementChild.remove();
        }
        const count = this.rowsEl.children.length;
        this.addBtn.hidden = !pareto || count >= this.MAX_OBJECTIVES;
        this.rowsEl.querySelectorAll('.objective-remove').forEach((btn) => { btn.hidden = !pareto || count <= 2; });
        document.getElementById('objectivesLabel').textContent = pareto ? 'Objectives (2-4)' : 'Objective';

        this.form.querySelectorAll('.mode-knobs').forEach((fs) => {
            const modes = (fs.dataset.modes || '').split(/\s+/);
            fs.hidden = !modes.includes(mode);
            fs.querySelectorAll('[data-modes]').forEach((part) => {
                part.hidden = !(part.dataset.modes || '').split(/\s+/).includes(mode);
            });
        });
        const hint = document.getElementById('sweepModeHint');
        if (hint) {
            hint.textContent = {
                grid: 'Every combination (or a budget-sized random sample of them), ranked by the objective.',
                optuna: 'Optuna TPE proposes the next combination from the scores so far.',
                genetic: 'A genetic algorithm evolves a population of combinations.',
                pareto: 'Optuna NSGA-II searches for the trade-off front of 2-4 objectives.',
            }[mode] || '';
        }
        this.validateObjectives();
        strategyUI.updateTotalCombinations();
    },

    validateObjectives() {
        const problems = this.objectiveProblems();
        const mode = this.mode();
        const hint = document.getElementById('objectivesHint');
        if (hint) {
            hint.classList.toggle('hint-error', problems.length > 0);
            hint.textContent = problems.length
                ? problems.join(' ')
                : (mode === 'pareto' ? 'The sweep keeps every run no other run beats on all objectives.' : '');
        }
        return problems;
    },

    /** Problems of the objective rows (a metric used twice, a missing direction...). */
    objectiveProblems() {
        if (!this.rowsEl) return [];
        const objs = this.objectives();
        const problems = [];
        const mode = this.mode();
        if (!objs.length) problems.push('Choose an objective.');
        if (mode === 'pareto' && objs.length < 2) problems.push('Pareto sweeps need at least two objectives.');
        if (objs.length > this.MAX_OBJECTIVES) problems.push(`At most ${this.MAX_OBJECTIVES} objectives.`);
        const seen = new Set();
        objs.forEach((o) => {
            if (!o.metric) problems.push('Every objective needs a metric.');
            if (seen.has(o.metric)) problems.push(`${metricCatalog.label(o.metric)} is used twice.`);
            seen.add(o.metric);
            if (o.direction !== 'maximize' && o.direction !== 'minimize') problems.push(`Choose a direction for ${metricCatalog.label(o.metric)}.`);
        });
        return problems;
    },

    /** Budget % rule (backend SweepRequest): a number from 0.1 to 100. Null when fine. */
    budgetProblem() {
        const el = document.getElementById('budgetPct');
        if (!el) return null;
        const text = String(el.value || '').trim();
        const budget = Number(text);
        // A number field holding text the browser cannot parse (e.g. "1e") reads as ''.
        if (el.validity && el.validity.badInput) return 'Budget must be a number from 0.1 to 100 % (the field does not hold a number).';
        if (text === '') return 'Budget must be a number from 0.1 to 100 % (the field is empty).';
        if (!Number.isFinite(budget) || budget < 0.1 || budget > 100) return 'Budget must be a number from 0.1 to 100 %.';
        return null;
    },

    /** Concurrent backtests rule (backend SweepRequest): a whole number from 1 to 16. Null when fine. */
    concurrencyProblem() {
        const el = document.getElementById('concurrency');
        if (!el) return null;
        const text = String(el.value || '').trim();
        const value = Number(text);
        if (text === '' || !Number.isInteger(value) || value < 1 || value > 16) {
            return 'Concurrent backtests must be a whole number from 1 to 16.';
        }
        return null;
    },

    /**
     * Budget and concurrency checked like Start checks them, each marked
     * under its field (red border, aria-invalid, message). Returns the problems.
     */
    settingsErrors() {
        const out = [];
        [['budgetPct', this.budgetProblem()], ['concurrency', this.concurrencyProblem()]].forEach(([id, problem]) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.classList.toggle('input-invalid', !!problem);
            if (problem) el.setAttribute('aria-invalid', 'true'); else el.removeAttribute('aria-invalid');
            this.setKnobError(el, problem ? problem.replace(/^(Budget|Concurrent backtests) must/, 'Must') : '');
            if (problem) out.push(problem);
        });
        return out;
    },

    /** Optimizer settings of the visible fieldset: only filled fields, validated. */
    knobs() {
        const mode = this.mode();
        const out = {};
        const errors = [];
        const fieldset = mode === 'genetic' ? document.getElementById('geneticKnobs')
            : (mode === 'optuna' || mode === 'pareto') ? document.getElementById('optunaKnobs') : null;
        if (!fieldset) return { params: null, errors };
        fieldset.querySelectorAll('[data-knob]').forEach((el) => {
            if (el.closest('[hidden]')) {
                this.setKnobError(el, '');
                return;
            }
            const text = String(el.value || '').trim();
            el.classList.remove('input-invalid');
            this.setKnobError(el, '');
            // A number field holding text the browser cannot parse reads as ''.
            if (text === '' && !(el.validity && el.validity.badInput)) return;
            const label = (fieldset.querySelector(`label[for="${el.id}"]`) || {}).textContent || el.dataset.knob;
            const value = Number(text);
            const bad = (why) => {
                errors.push(`${label}: ${why}`);
                el.classList.add('input-invalid');
                this.setKnobError(el, why);
            };
            if (text === '' || !Number.isFinite(value)) return bad('enter a number.');
            if (el.dataset.kind === 'int' && !Number.isInteger(value)) return bad('enter a whole number.');
            if (el.dataset.min !== undefined && value < Number(el.dataset.min)) return bad(`must be at least ${el.dataset.min}.`);
            if (el.dataset.max !== undefined && value > Number(el.dataset.max)) return bad(`must be at most ${el.dataset.max}.`);
            if (el.dataset.minExclusive !== undefined && value <= Number(el.dataset.minExclusive)) return bad(`must be more than ${el.dataset.minExclusive}.`);
            out[el.dataset.knob] = value;
        });
        if (mode === 'genetic' && out.elitism_size !== undefined && out.population_size !== undefined
            && out.elitism_size >= out.population_size) {
            errors.push('Elitism size must be smaller than the population size.');
            const elitism = document.getElementById('gaElitism');
            if (elitism) {
                elitism.classList.add('input-invalid');
                this.setKnobError(elitism, `must be smaller than the population size (${out.population_size}).`);
            }
        }
        return { params: Object.keys(out).length ? out : null, errors };
    },

    /** The red hint under an optimizer field (created on first use), like the range rows' errors. */
    setKnobError(el, message) {
        const id = `${el.id}Error`;
        let hint = document.getElementById(id);
        if (!hint) {
            if (!message) return;
            hint = document.createElement('small');
            hint.id = id;
            hint.className = 'field-hint hint-error knob-error';
            hint.setAttribute('aria-live', 'polite');
            el.insertAdjacentElement('afterend', hint);
            const described = (el.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
            if (!described.includes(id)) el.setAttribute('aria-describedby', described.concat(id).join(' '));
        }
        hint.textContent = message ? `${message[0].toUpperCase()}${message.slice(1)}` : '';
        hint.hidden = !message;
    },

    /** The POST /api/sweeps body for the current form, or the problems blocking it. */
    buildPayload({ forPlan = false } = {}) {
        const errors = [];
        const name = String(document.getElementById('sweepName').value || '').trim() || (forPlan ? 'plan preview' : '');
        if (!name) errors.push('Enter a sweep name.');

        const selected = strategyUI.getSelectedStrategies();
        if (!selected.length) errors.push('Choose at least one strategy under "1. Strategies" in the Sweep Builder.');

        const mode = this.mode();
        const objectives = this.objectives();
        errors.push(...this.validateObjectives());

        const budget = Number(document.getElementById('budgetPct').value);
        const concurrency = Number(document.getElementById('concurrency').value);
        errors.push(...this.settingsErrors());

        const knobs = this.knobs();
        errors.push(...knobs.errors);

        const sweep = strategyUI.collectSweepRanges();
        if (sweep.errors.length) errors.push(`Fix the sweep ranges first:\n${sweep.errors.join('\n')}`);
        else if (!sweep.included) {
            errors.push('Tick at least one parameter row to sweep, then set its range or values list '
                + '(for example Short Put Delta = 0.10, 0.16, 0.22, 0.28).');
        } else {
            // The backend caps the backtests a sweep runs (budget x strategies),
            // not the size of the search space.
            const plan = strategyUI.planSweep(sweep);
            const problem = strategyUI.sweepBudgetProblem(plan);
            if (problem) errors.push(problem);
            // The same message as the plan preview: the backend refuses a
            // strategy that defines none of the ticked parameters.
            const idle = strategyUI.idleProblem(plan);
            if (idle) errors.push(idle);
        }
        if (forPlan) {
            // The plan preview needs a valid body, not a name.
            const blocking = errors.filter(t => t !== 'Enter a sweep name.');
            if (blocking.length) return { errors: blocking, payload: null };
        } else if (errors.length) {
            return { errors, payload: null };
        }

        const payload = {
            name,
            strategy_ids: selected.map(s => s.id),
            sweep_mode: mode,
            objective_metric: objectives[0].metric,
            objective_direction: objectives[0].direction,
            objectives,
            budget_pct: budget,
            overwrite_existing: document.getElementById('overwriteExisting').checked,
            concurrency,
            // Every mode searches the ticked rows, sent exactly as shown.
            grid_params: sweep.ranges,
        };
        if (knobs.params && (mode === 'optuna' || mode === 'pareto')) payload.optuna_params = knobs.params;
        if (knobs.params && mode === 'genetic') payload.genetic_params = knobs.params;
        if (!forPlan) {
            // The backend plan of exactly this body (the red plan preview):
            // every combination refused by the definition check would only
            // record failed runs, so Start refuses it with the same words.
            const refused = strategyUI.serverPlanProblem(payload);
            if (refused) return { errors: [refused], payload: null };
        }
        return { errors: [], payload };
    },

    async submit() {
        // A second press (or Enter) while the backend queues the first launch does nothing.
        if (this._launching) return;
        const { errors, payload } = this.buildPayload();
        if (errors.length) {
            alertModal.show('Sweep Builder', errors.join('\n'));
            return;
        }
        const button = document.getElementById('startSweepBtn');
        // Where the focus goes back once the launch dialog closes: the control
        // that started it (Start Sweep, or the field Enter was pressed in).
        const active = document.activeElement;
        const back = active && active !== document.body && this.form && this.form.contains(active) ? active : button;
        const planned = strategyUI.planSweep();
        const busy = this.setLaunching(true, planned);
        try {
            const result = await api.createSweep(payload);
            this.setLaunching(false, null, busy);
            const text = this.launchSummary(result, payload, planned);
            this.showLastPlan(this.launchSummary(result, payload, planned, { past: true }));
            alertModal.show('Sweep Created', text, { returnFocus: back });
            await queueUI.loadSweeps();
            // The new card may sit below the queue's fold: scrolled into view
            // inside the list (the dialog keeps the focus).
            if (result && result.batch_id !== undefined) queueUI.revealCard(result.batch_id, { highlight: true });
            // Reset only the sweep name; the ranges stay so a follow-up sweep
            // does not have to be re-typed.
            document.getElementById('sweepName').value = '';
            strategyUI.updateTotalCombinations();
        } catch (error) {
            this.setLaunching(false, null, busy);
            const missing = this.missingStrategies(error);
            alertModal.show(this.errorTitle(error), this.errorText(error), { returnFocus: back });
            if (missing.length) {
                // Another tab or user deleted it: refresh the library, which
                // drops the stale selection with a notice on the card.
                await strategyUI.loadStrategies();
            }
        } finally {
            this.setLaunching(false, null, busy);
        }
    },

    /**
     * Start Sweep while POST /api/sweeps is pending: the backend checks the
     * cache before it queues, which takes seconds for a large sweep. The
     * button says so (aria-busy, aria-disabled) and a polite status line
     * counts what is queued; both are restored when the answer (or an error)
     * arrives. The button keeps its focus: it is never made ``disabled``
     * (that would drop the focus to the page), a second press is ignored by
     * submit() instead. Returns the button's own label (for the restore).
     */
    setLaunching(on, planned = null, label = null) {
        const button = document.getElementById('startSweepBtn');
        const status = document.getElementById('sweepLaunchStatus');
        if (on) {
            this._launching = true;
            const own = button ? button.textContent : 'Start Sweep';
            if (button) {
                button.textContent = 'Starting sweep\u2026';
                button.setAttribute('aria-busy', 'true');
                button.setAttribute('aria-disabled', 'true');
            }
            if (status) {
                const total = planned && Number.isFinite(planned.total) ? planned.total : null;
                status.textContent = total
                    ? `Queuing ${total.toLocaleString()} backtest${total === 1 ? '' : 's'}\u2026 The backend checks each `
                        + 'one against the cache first, which can take a while for a large sweep.'
                    : 'Starting the sweep\u2026';
                status.hidden = false;
            }
            return own;
        }
        this._launching = false;
        if (button && button.getAttribute('aria-busy') === 'true') {
            button.textContent = label || 'Start Sweep';
            button.removeAttribute('aria-busy');
        }
        if (button) button.removeAttribute('aria-disabled');
        if (status) {
            status.textContent = '';
            status.hidden = true;
        }
        return label;
    },

    errorTitle(error) {
        if (error.status === 422) return 'Sweep rejected by the backend';
        if (error.status === 401) return 'Not logged in to the platform';
        if (error.status === 409) return 'Sweep conflict';
        return 'Create Sweep Failed';
    },

    /** UUIDs a 422 says no longer exist ("Strategy <uuid> does not exist ..."). */
    missingStrategies(error) {
        if (!error || error.status !== 422 || !Array.isArray(error.detail)) return [];
        const out = [];
        error.detail.forEach((item) => {
            const m = /Strategy (\S+) does not exist/.exec(String((item && item.msg) || item || ''));
            if (m) out.push(m[1]);
        });
        return out;
    },

    /** A deleted strategy's refusal in words: its display name, never a bare UUID. */
    readableMissing(msg) {
        return String(msg).replace(/Strategy (\S+) does not exist \(re-select it in the builder\)\.?/g, (m, uuid) => {
            const known = strategyUI.strategies.find(s => s.id === uuid)
                || ((strategyUI._selectedNames && strategyUI._selectedNames.get(uuid)) ? { name: strategyUI._selectedNames.get(uuid) } : null);
            return known
                ? `The strategy "${known.name}"${known.strategy_id ? ` (${known.strategy_id})` : ''} no longer exists: it was deleted from the library. It is removed from the selection; start the sweep again without it.`
                : 'One selected strategy no longer exists: it was deleted from the library. It is removed from the selection; start the sweep again without it.';
        });
    },

    /** The backend's answer, each 422 item naming its field (with the parameter label for grid_params). */
    errorText(error) {
        if (error.status !== 422 || !Array.isArray(error.detail)) return error.message;
        if (this.missingStrategies(error).length) {
            return error.detail.map(item => this.readableMissing((item && item.msg) || item)).join('\n');
        }
        return ApiClient.formatErrorDetail(error.detail, error.status, {
            fieldLabel: (parts) => {
                const i = parts.indexOf('grid_params');
                const name = i >= 0 ? parts[i + 1] : null;
                if (name && strategyUI.catalogDefinitions()[name]) return strategyUI.paramLabel(name);
                if (parts[0] === 'strategy_ids' && Number.isInteger(parts[1])) {
                    const s = strategyUI.getSelectedStrategies()[parts[1]];
                    return s ? s.name : null;
                }
                return null;
            },
        });
    },

    /**
     * What the backend planned (POST /api/sweeps: total, search_space and the
     * per-strategy plan), next to what the form estimated before launch.
     */
    launchSummary(result, payload, planned, { past = false } = {}) {
        const n = (v) => (Number.isFinite(Number(v)) ? Number(v).toLocaleString() : fmt.DASH);
        // The alert says what the sweep is now; the "Last launch" line stays on
        // the page while the sweep runs on, so it says what it was at launch.
        const lines = [past
            ? `Sweep #${result.batch_id} "${payload.name}" was ${result.status || 'queued'} at ${fmt.time(new Date())}; `
                + 'the Queue below shows how it is doing now.'
            : `Sweep #${result.batch_id} "${payload.name}" is ${result.status || 'queued'}.`];
        if (result.total !== undefined) {
            lines.push(`The backend planned ${n(result.total)} backtest${Number(result.total) === 1 ? '' : 's'}`
                + (result.search_space !== undefined ? ` over a search space of ${n(result.search_space)} combination${Number(result.search_space) === 1 ? '' : 's'}.` : '.'));
        }
        const rows = Array.isArray(result.strategies) ? result.strategies : [];
        if (rows.length) {
            lines.push('Per strategy:');
            rows.forEach((row) => {
                const lib = strategyUI.strategies.find(s => s.id === row.strategy_uuid);
                const label = (lib && lib.name) || row.name || row.strategy_id || row.strategy_uuid;
                const params = Array.isArray(row.params) && row.params.length
                    ? ` (${row.params.map(p => strategyUI.paramLabel(p)).join(', ')})` : '';
                lines.push(`- ${label}: ${n(row.budget)} of ${n(row.search_space)}${params}`);
            });
        }
        // The split of the plan preview of this very body (refused / repeated
        // combinations) when the form has it; the launch answer has totals only.
        const preview = strategyUI.serverPlanOf(payload);
        const counts = StrategyUI.cachePlanText(result, preview ? preview.strategies : null);
        if (counts) {
            const cap = counts.text.charAt(0).toUpperCase() + counts.text.slice(1);
            const extra = counts.problem || counts.note;
            lines.push(`${cap}.${extra ? ` ${extra}` : ''}`);
        }
        if (planned && result.total !== undefined && Number(result.total) !== planned.total) {
            lines.push(`The form estimated ${planned.total.toLocaleString()}; the backend's plan is the one that runs.`);
        }
        // Reused cached runs that end before the newest window (fewer sessions).
        const stale = StrategyUI.staleCacheText(result.stale_cache);
        if (stale && !payload.overwrite_existing) {
            lines.push(stale);
        } else if (result.window_warning && !payload.overwrite_existing) {
            const said = StrategyUI.planWarning(result.window_warning);
            if (said) lines.push(said);
        }
        lines.push(payload.overwrite_existing
            ? 'Overwrite is on: every combination is backtested again, cached results included.'
            : 'Combinations already backtested with the same code are reused from the cache and counted as '
                + '"Skipped (cached)"; if all of them are cached, the sweep completes without running a new backtest. '
                + 'Tick "Overwrite existing runs" to re-run them.');
        return lines.join('\n');
    },

    /** The last launch's plan, one line per item (the element keeps line breaks). */
    showLastPlan(text) {
        const el = document.getElementById('lastSweepPlan');
        if (!el) return;
        el.textContent = `Last launch: ${text}`;
        el.hidden = false;
    },
};

// Export for global access
window.app = {
    authUI,
    strategyUI,
    queueUI,
    resultsUI,
    sweepForm,
    metricCatalog,
    api,
};