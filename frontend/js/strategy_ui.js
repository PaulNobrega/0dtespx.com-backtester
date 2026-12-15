/**
 * Strategy library UI: browse, select, build, edit, import, export strategies
 *
 * The builder is organized with tabs (Entry / Exit & Risk / Position), driven
 * by the catalog returned from GET /api/params/catalog:
 *   { groups: {entry: {label, sections:[{name, params}]}}, definitions: {...} }
 * Parameters are added only from a dropdown of supported params (no free text),
 * so users can never invent options the backtester cannot run.
 */

class StrategyUI {
    constructor() {
        this.strategies = [];
        this.paramCatalog = null;
        this.signalCatalog = null;
        this.selectedIds = new Set(); // strategy UUIDs selected for sweeps
        this._builderValues = {};      // param name -> value for the open builder
    }

    async init() {
        // Load parameter catalog
        try {
            this.paramCatalog = await api.getParamCatalog();
        } catch (error) {
            console.error('Failed to load parameter catalog:', error);
            this.paramCatalog = { groups: {}, definitions: {} };
        }

        // Load selectable entry models + structures from the backend so the UI can
        // never offer a signal_type the generator cannot emit.
        this.signalCatalog = null;
        try {
            this.signalCatalog = await api.getSignals();
            this.populateSignalTypeSelect();
        } catch (error) {
            console.error('Failed to load signal catalog:', error);
        }

        // Load existing strategies
        await this.loadStrategies();

        // Button handlers
        document.getElementById('addStrategyBtn').addEventListener('click', () => {
            this.openBuilder(null);
        });

        document.getElementById('importStrategiesBtn').addEventListener('click', () => {
            this.importStrategies();
        });

        document.getElementById('exportStrategiesBtn').addEventListener('click', () => {
            this.exportStrategies();
        });

        const deleteAllBtn = document.getElementById('deleteAllStrategiesBtn');
        if (deleteAllBtn) {
            deleteAllBtn.addEventListener('click', () => {
                this.deleteAllStrategies();
            });
        }

        // Strategy search filter
        const searchEl = document.getElementById('strategySearch');
        if (searchEl) {
            searchEl.addEventListener('input', () => {
                this.renderStrategies();
            });
        }

        // Builder modal
        document.getElementById('closeStrategyBuilderModal').addEventListener('click', () => {
            this.closeBuilder();
        });
        const addParamBtn = document.getElementById('addParamBtn');
        if (addParamBtn) {
            addParamBtn.addEventListener('click', () => {
                this.openParamPicker();
            });
        }
        // The form handler uses preventDefault, so native `required` attributes
        // stay for clarity but cannot block submission.
        document.getElementById('sbSignalType').addEventListener('change', () => {
            this.onEntryModelChange();
        });
        document.getElementById('sbStructure').addEventListener('change', () => {
            this.applyStructure(document.getElementById('sbStructure').value, this._builderValues.STRUCTURE);
        });
        document.querySelectorAll('#starlarkModal .code-tab').forEach(btn => {
            btn.addEventListener('click', () => this.showCodeTab(btn.dataset.codeTab));
        });
        const copyBtn = document.getElementById('copyStarlarkBtn');
        if (copyBtn) copyBtn.addEventListener('click', () => this.copyCurrentCode());
        document.getElementById('validateStrategyBtn').addEventListener('click', () => {
            this.validateCurrentBuilder();
        });
        document.getElementById('strategyBuilderForm').addEventListener('submit', (e) => {
            e.preventDefault();
            this.saveBuilder();
        });

        // Parameters are edited in fixed Entry / Exit sections; switching groups
        // is handled by renderBuilderTabs() and needs no listener here.

        // Sweep selection controls
        document.getElementById('selectAllStrategies').addEventListener('click', () => {
            document.querySelectorAll('#strategySelectList .strategy-select-item input').forEach(cb => {
                cb.checked = true;
                this.selectedIds.add(cb.value);
            });
            this.updateSelectionCount();
            this.refreshSweepRanges();
        });
        document.getElementById('clearStrategySelection').addEventListener('click', () => {
            document.querySelectorAll('#strategySelectList .strategy-select-item input').forEach(cb => {
                cb.checked = false;
            });
            this.selectedIds.clear();
            this.updateSelectionCount();
            this.refreshSweepRanges();
        });

        // Sweep param ranges panel depends on selection
        const sweepSelectList = document.getElementById('strategySelectList');
        if (sweepSelectList) {
            sweepSelectList.addEventListener('change', () => this.refreshSweepRanges());
        }

        this.updateSelectionCount();
    }

    async loadStrategies() {
        try {
            this.strategies = await api.listStrategies();
            this.renderStrategies();
            this.renderSelectionList();
            this.updateSummary();
        } catch (error) {
            console.error('Failed to load strategies:', error);
        }
    }

    // ----- Library card grid -----

    renderStrategies() {
        const container = document.getElementById('strategyList');
        container.innerHTML = '';

        const searchEl = document.getElementById('strategySearch');
        const query = searchEl ? searchEl.value.trim().toLowerCase() : '';
        const filtered = query
            ? this.strategies.filter(s =>
                s.name.toLowerCase().includes(query) ||
                s.strategy_id.toLowerCase().includes(query) ||
                s.signal_type.toLowerCase().includes(query))
            : this.strategies;

        if (filtered.length === 0) {
            container.innerHTML = '<p class="empty-note">No strategies yet. Create one with "New Strategy" or import a JSON file.</p>';
            return;
        }

        filtered.forEach(strategy => {
            const card = document.createElement('div');
            card.className = 'strategy-card';

            const badges = this.getStrategyBadges(strategy);

            card.innerHTML = `
                <h4>${this.escape(strategy.name)}</h4>
                <p>id: ${this.escape(strategy.strategy_id)} | ${this.escape(strategy.signal_type)}</p>
                <div class="strategy-badges">${badges}</div>
                <div class="strategy-card-actions">
                    <button class="btn btn-sm" onclick="strategyUI.viewStrategy('${strategy.id}')">Code</button>
                    <button class="btn btn-sm" onclick="strategyUI.openBuilder('${strategy.id}')">Edit</button>
                    <button class="btn btn-sm btn-danger" onclick="strategyUI.deleteStrategy('${strategy.id}')">Delete</button>
                </div>
            `;

            container.appendChild(card);
        });
    }

    // ----- Sweep selection checklist -----

    renderSelectionList() {
        const container = document.getElementById('strategySelectList');
        container.innerHTML = '';

        if (this.strategies.length === 0) {
            container.innerHTML = '<p class="empty-note">No strategies yet. Build one in the Strategy Library first.</p>';
            this.updateSelectionCount();
            return;
        }

        // Drop stale ids
        const validIds = new Set(this.strategies.map(s => s.id));
        this.selectedIds = new Set([...this.selectedIds].filter(id => validIds.has(id)));

        this.strategies.forEach(strategy => {
            const row = document.createElement('label');
            row.className = 'strategy-select-item' + (this.selectedIds.has(strategy.id) ? ' selected' : '');

            const checked = this.selectedIds.has(strategy.id) ? 'checked' : '';
            row.innerHTML = `
                <input type="checkbox" value="${strategy.id}" ${checked}>
                <span class="select-item-name">${this.escape(strategy.name)}</span>
                <span class="select-item-meta">${this.escape(strategy.signal_type)}</span>
            `;

            const box = row.querySelector('input');
            box.addEventListener('change', (e) => {
                if (e.target.checked) {
                    this.selectedIds.add(strategy.id);
                    row.classList.add('selected');
                } else {
                    this.selectedIds.delete(strategy.id);
                    row.classList.remove('selected');
                }
                this.updateSelectionCount();
                // Refresh the sweep ranges for the new selection. Clicking the
                // label fires the box's change event, which does not bubble, so
                // the container listener alone misses it.
                this.refreshSweepRanges();
            });

            container.appendChild(row);
        });

        this.updateSelectionCount();
        this.refreshSweepRanges();
    }

    updateSelectionCount() {
        const el = document.getElementById('selectionCount');
        if (el) {
            el.textContent = `${this.selectedIds.size} selected`;
        }
        this.updateTotalCombinations();
    }

    getSelectedStrategies() {
        return this.strategies.filter(s => this.selectedIds.has(s.id));
    }

    // ----- Summary -----

    updateSummary() {
        const el = document.getElementById('wtSummaryContent');
        if (!el) return;
        let wt = 0;
        this.strategies.forEach(s => {
            if (this.getStrategyBadges(s).includes('badge-whispertrades')) wt += 1;
        });
        // Every strategy is exactly one of the two, so the split always totals.
        const custom = this.strategies.length - wt;
        el.innerHTML = `
            <strong>${this.strategies.length}</strong> strategies in library
            &nbsp;|&nbsp; <span class="badge badge-whispertrades">${wt} WhisperTrades</span>
            &nbsp; <span class="badge badge-non-whispertrades">${custom} Custom</span>
        `;
    }

    // ----- Badges -----

    /**
     * A strategy is WhisperTrades-compatible only when every parameter it uses
     * maps to a setting a WhisperTrades bot can express â€” in that case the entry
     * model must also be one the platform supports (fixed time entry). Anything
     * that relies on this backtester's own signal engine is Custom, and a strategy
     * is never both.
     */
    getStrategyBadges(strategy) {
        const params = strategy.parameters || {};
        const defs = this.catalogDefinitions();

        let hasCustomOnly = false;
        Object.keys(params).forEach(name => {
            // STRUCTURE describes which option structure every backtest runs and
            // is simply not part of the WhisperTrades-surface classification;
            // all its values are replicable on WhisperTrades, so ignore it here.
            if (name === 'STRUCTURE') return;

            const def = defs[name];
            const category = def ? (def.category || 'non_whispertrades')
                                 : (this.paramCategoryOf(name) || 'non_whispertrades');
            if (category !== 'whispertrades') hasCustomOnly = true;
        });

        // Entry models the 0dtespx/WhisperTrades engine cannot reproduce.
        const customModels = { orb_fade: true, gex: true, beta: true };
        if (customModels[String(strategy.signal_type || '').toLowerCase()]) {
            hasCustomOnly = true;
        }

        if (!hasCustomOnly) {
            return '<span class="badge badge-whispertrades">WhisperTrades</span>';
        }
        return '<span class="badge badge-non-whispertrades">Custom</span>';
    }

    paramCategoryOf(name) {
        // The definition's own category is authoritative; the server whitelists are a
        // fallback for names missing from builder_definitions.
        const def = this.catalogDefinitions()[name];
        if (def && def.category === 'whispertrades') return 'whispertrades';
        const cat = this.paramCatalog;
        if (!cat) return null;
        if ((cat.whispertrades || []).includes(name)) return 'whispertrades';
        if ((cat.non_whispertrades || []).includes(name)) return 'non_whispertrades';
        return def ? 'non_whispertrades' : null;
    }

    // ----- Catalog helpers -----

    populateSignalTypeSelect() {
        const sel = document.getElementById('sbSignalType');
        if (!sel) return;
        sel.innerHTML = '';
        const models = (this.signalCatalog && this.signalCatalog.entry_models) || [];
        if (!models.length) {
            sel.innerHTML = '<option value="time">Fixed time entry</option>';
            return;
        }
        models.forEach(m => {
            const opt = document.createElement('option');
            opt.value = m.key;
            opt.textContent = m.label;
            opt.title = m.description || '';
            sel.appendChild(opt);
        });
    }

    catalogDefinitions() {
        if (!this.paramCatalog) return {};
        return this.paramCatalog.builder_definitions || this.paramCatalog.definitions || {};
    }

    catalogGroups() {
        if (!this.paramCatalog) return {};
        return this.paramCatalog.groups || {};
    }

    /** Backend-provided display order of sections for a builder category. */
    sectionOrderFor(category) {
        const map = (this.paramCatalog && this.paramCatalog.section_order) || {};
        return map[category] || [];
    }

    /**
     * Catalog-internal parameters required by an exit method but exempt from the
     * "add parameter" menu (they are auto-added with EXIT_METHOD and must not be
     * duplicated by hand). USE_TRAILING_STOP is the legacy WhisperTrades toggle
     * and TRAILING_STOP_ENABLED the custom trailing-stop flag; both are now
     * superseded by EXIT_METHOD, so they stay hidden to avoid a duplicate
     * "trailing stop enable" row next to the exit method select.
     */
    static EXIT_METHOD_INTERNAL = ['ENTRY_MIN_EPOCH', 'USE_TRAILING_STOP', 'TRAILING_STOP_ENABLED'];

    /** Exit methods whose schedule/steps are time-based (minutes from entry). */
    static TIME_BASED_METHODS = ['graduated_tp', 'graduated_sl'];

    /**
     * Parameters each EXIT_METHOD needs to actually fire. Selecting an exit
     * method adds exactly these, so the related settings are always captured;
     * the legacy USE_TRAILING_STOP param is dropped because EXIT_METHOD replaces
     * it. Kept in sync with backend.param_catalog.exit_method_requires().
     */
    static EXIT_METHOD_REQUIRES = {
        standard: [],
        trailing_profit: ['ARM_PCT', 'TRAIL_PCT'],
        trailing_stop: ['TRAIL_PCT'],
        graduated_tp: ['GRADUATED_TP', 'ENTRY_MIN_EPOCH'],
        graduated_sl: ['GRADUATED_SL', 'ENTRY_MIN_EPOCH'],
    };

    /** Parameters every structure needs, regardless of legs. */
    static BASE_REQUIRED = [
        'DAYS_OF_WEEK', 'ENTRY_TIME_START', 'ENTRY_TIME_END', 'FREQUENCY',
        'PROFIT_TARGET_PCT', 'STOP_LOSS_PCT', 'POSITION_SIZE',
    ];

    /** Leg-specific parameters each option structure needs to build its legs. */
    static STRUCTURE_REQUIRES = {
        pcs: ['SHORT_PUT_DELTA', 'LONG_PUT_METHOD', 'LONG_PUT_VALUE', 'MAX_SPREAD_WIDTH', 'SHORT_DELTA_STOP'],
        ccs: ['SHORT_CALL_DELTA', 'LONG_CALL_METHOD', 'LONG_CALL_VALUE', 'MAX_SPREAD_WIDTH', 'SHORT_DELTA_STOP'],
        ic: ['SHORT_PUT_DELTA', 'LONG_PUT_METHOD', 'LONG_PUT_VALUE', 'SHORT_CALL_DELTA',
            'LONG_CALL_METHOD', 'LONG_CALL_VALUE', 'MAX_SPREAD_WIDTH', 'SHORT_DELTA_STOP'],
        short_straddle: ['WING_WIDTH'],
        short_strangle: ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA', 'STRANGLE_LONG_METHOD',
            'STRANGLE_LONG_VALUE', 'SHORT_DELTA_STOP'],
        long_straddle: [],
        put_debit_spread: ['SHORT_PUT_DELTA', 'LONG_PUT_METHOD', 'LONG_PUT_VALUE', 'MAX_SPREAD_WIDTH'],
        call_debit_spread: ['SHORT_CALL_DELTA', 'LONG_CALL_METHOD', 'LONG_CALL_VALUE', 'MAX_SPREAD_WIDTH'],
        short_butterfly: ['WING_WIDTH'],
    };

    /** Reading order inside a section: earliest before latest, arm before trail... */
    static READING_ORDER = [
        'DAYS_OF_WEEK', 'ENTRY_TIME_START', 'ENTRY_TIME_END', 'FREQUENCY',
        'SHORT_PUT_DELTA', 'LONG_PUT_METHOD', 'LONG_PUT_VALUE',
        'SHORT_CALL_DELTA', 'LONG_CALL_METHOD', 'LONG_CALL_VALUE',
        'STRANGLE_LONG_METHOD', 'STRANGLE_LONG_VALUE', 'WING_WIDTH', 'SPREAD_WIDTH', 'MAX_SPREAD_WIDTH',
        'EXIT_METHOD', 'PROFIT_TARGET_PCT', 'STOP_LOSS_PCT', 'SHORT_DELTA_STOP',
        'ARM_PCT', 'TRAIL_PCT', 'GRADUATED_TP', 'GRADUATED_SL',
        'POSITION_SIZE',
    ];

    static readingRank(name) {
        const i = StrategyUI.READING_ORDER.indexOf(name);
        return i < 0 ? Infinity : i;
    }

    /** Add a structure's required params (keeping user values), drop the previous one's extras. */
    applyStructure(structure, previous) {
        const defs = this.catalogDefinitions();
        const values = this._builderValues || (this._builderValues = {});
        const needed = new Set([
            ...StrategyUI.BASE_REQUIRED,
            ...(StrategyUI.STRUCTURE_REQUIRES[structure] || []),
        ]);
        if (previous && previous !== structure) {
            (StrategyUI.STRUCTURE_REQUIRES[previous] || []).forEach((name) => {
                if (!needed.has(name)) delete values[name];
            });
        }
        values.STRUCTURE = structure;
        needed.forEach((name) => {
            if (values[name] !== undefined || !defs[name]) return;
            const def = defs[name];
            values[name] = (def.default !== undefined && def.default !== null)
                ? def.default
                : this.emptyValueFor(def);
        });
        this.renderBuilderTabs();
    }

    /** Apply an exit method: swap in its parameters, drop superseded ones. */
    applyExitMethod(method) {
        const defs = this.catalogDefinitions();
        const values = this._builderValues || (this._builderValues = {});
        const requires = StrategyUI.EXIT_METHOD_REQUIRES[method] || [];

        // Legacy toggle is superseded by EXIT_METHOD.
        delete values.USE_TRAILING_STOP;
        Object.keys(StrategyUI.EXIT_METHOD_REQUIRES).forEach((key) => {
            (StrategyUI.EXIT_METHOD_REQUIRES[key] || []).forEach((name) => {
                if (!requires.includes(name)) delete values[name];
            });
        });

        values.EXIT_METHOD = method;
        requires.forEach((name) => {
            if (values[name] === undefined) {
                const def = defs[name] || {};
                values[name] = (def.default !== undefined && def.default !== null)
                    ? def.default
                    : this.emptyValueFor(def);
            }
        });

        this.renderBuilderTabs();
    }

    paramLabel(name) {
        const def = this.catalogDefinitions()[name];
        return def && def.label ? def.label : name;
    }

    exitMethodLabel(value) {
        const labels = {
            standard: 'Standard (fixed profit target + stop loss)',
            trailing_profit: 'Trailing profit (WhisperTrades: arm at ARM%, trail at Trail%)',
            trailing_stop: 'Trailing stop (custom: trail from entry, no ARM)',
            graduated_tp: 'Graduated take profit % (minutes, % steps)',
            graduated_sl: 'Graduated stop loss % (minutes, % steps)',
        };
        return labels[value] || value;
    }

    /**
     * Exit methods a saved strategy uses. Older rows only carry the legacy
     * USE_TRAILING_STOP toggle, which still selects the trailing behaviour.
     */
    strategyExitMethod(params) {
        const method = String((params || {}).EXIT_METHOD || '').trim().toLowerCase();
        if (method) return method;
        return (params || {}).USE_TRAILING_STOP ? 'trailing_stop' : 'standard';
    }

    // ----- Builder (create / edit) -----

    openBuilder(uuid) {
        const modal = document.getElementById('strategyBuilderModal');
        const form = document.getElementById('strategyBuilderForm');
        document.getElementById('validationResult').innerHTML = '';

        form.reset();
        document.getElementById('sbUuid').value = uuid || '';
        document.getElementById('strategyBuilderTitle').textContent = uuid ? 'Edit Strategy' : 'New Strategy';

        this._builderValues = {};

        if (uuid) {
            const s = this.strategies.find(x => x.id === uuid);
            if (!s) return;
            document.getElementById('sbName').value = s.name;
            document.getElementById('sbStrategyId').value = s.strategy_id;
            document.getElementById('sbStrategyId').readOnly = true; // id is fixed after creation
            this._editingOriginalId = s.strategy_id;
            const sel = document.getElementById('sbSignalType');
            if ([...sel.options].some(o => o.value === s.signal_type)) {
                sel.value = s.signal_type;
            }
            this._builderValues = JSON.parse(JSON.stringify(s.parameters || {}));
            this._builderValues.STRUCTURE = this._builderValues.STRUCTURE || 'pcs';
            const structSel = document.getElementById('sbStructure');
            if (structSel && [...structSel.options].some(o => o.value === this._builderValues.STRUCTURE)) {
                structSel.value = this._builderValues.STRUCTURE;
            }
            // Reflect the model's defaults for anything the saved row lacks.
            this.seedModelFilters(sel.value);
            // The saved exit method is re-applied last so its related params are
            // guaranteed to be captured (and unrelated ones dropped).
            this.applyExitMethod(this.strategyExitMethod(this._builderValues));
        } else {
            document.getElementById('sbStrategyId').readOnly = false;
            this._editingOriginalId = null;
            // Start an empty builder: entry-time defaults only, structure chosen
            // in its own dropdown, then capture the default exit method's params.
            this.seedModelFilters(document.getElementById('sbSignalType').value);
            this.applyStructure(document.getElementById('sbStructure').value);
            this.applyExitMethod(this.strategyExitMethod(this._builderValues));
        }

        this.renderBuilderTabs();
        modal.style.display = 'block';
    }

    closeBuilder() {
        document.getElementById('strategyBuilderModal').style.display = 'none';
    }

    switchBuilderTab(group) {
        // Kept for compatibility: the editor uses fixed Entry / Exit sections,
        // so there is nothing to toggle when a category changes.
        void group;
    }

    /**
     * Render the parameter editor as two labelled sections â€” Entry and
     * Exit / Risk. Within each, parameters already in use are listed first
     * (grouped by their catalog section), followed by an "Add parameter" menu
     * offering only supported params from that same category.
     */
    renderBuilderTabs() {
        const host = document.getElementById('paramEditor');
        if (!host) return;
        host.innerHTML = '';

        const defs = this.catalogDefinitions();
        const groups = this.catalogGroups();
        const categoryOrder = ['entry', 'exit', 'position'];
        const groupLabel = { entry: 'Entry', exit: 'Exit / Risk', position: 'Position' };

        // Always show Entry + Exit / Risk; include Position only when it holds params.
        const used = new Set(Object.keys(this._builderValues || {}).filter(n => n !== 'STRUCTURE'));
        const categories = categoryOrder.filter((cat) => {
            if (cat !== 'position') return true;
            return Object.keys(defs).some(n => (defs[n].group || 'entry') === cat)
                || [...used].some(n => (defs[n] || {}).group === cat);
        });

        categories.forEach((category) => {
            const section = document.createElement('section');
            section.className = 'param-category';
            section.dataset.category = category;

            const heading = document.createElement('h4');
            heading.className = 'param-category-title';
            heading.textContent = groupLabel[category] || (groups[category] ? groups[category].label : category);
            section.appendChild(heading);

            // Params of this category, ordered by the backend's section order so
            // the add-parameter menu follows the WhisperTrades UI layout.
            // STRUCTURE belongs to its own dropdown, not the category rows.
            const sectionRank = {};
            this.sectionOrderFor(category).forEach((secName, idx) => { sectionRank[secName] = idx; });
            const inCategory = Object.keys(defs)
                .filter(name => name !== 'STRUCTURE')
                .filter(name => (defs[name].group || 'entry') === category)
                .sort((a, b) => {
                    const ra = sectionRank[(defs[a] || {}).section] ?? Infinity;
                    const rb = sectionRank[(defs[b] || {}).section] ?? Infinity;
                    if (ra !== rb) return ra - rb;
                    const oa = StrategyUI.readingRank(a);
                    const ob = StrategyUI.readingRank(b);
                    if (oa !== ob) return oa === ob ? 0 : (oa < ob ? -1 : 1);
                    return a.localeCompare(b);
                });

            // Add-parameter menu first, so it is reachable without scrolling.
            const addBox = document.createElement('div');
            addBox.className = 'param-add-row';

            const select = document.createElement('select');
            select.className = 'param-add-select';
            const unused = inCategory
                .filter(name => !used.has(name))
                .filter(name => !StrategyUI.EXIT_METHOD_INTERNAL.includes(name));
            const emptyOption = document.createElement('option');
            emptyOption.value = '';
            emptyOption.textContent = `+ Add ${groupLabel[category]} parameter`;
            select.appendChild(emptyOption);
            unused.forEach(name => {
                const opt = document.createElement('option');
                opt.value = name;
                opt.textContent = this.paramLabel(name);
                select.appendChild(opt);
            });
            select.addEventListener('change', () => {
                const name = select.value;
                if (!name) return;
                const def = defs[name] || {};
                const method = this.strategyExitMethod(this._builderValues);
                // A graduated schedule is meaningless with no minutes-to-close epoch:
                // auto-carry the current one so the steps can actually fire.
                if (Object.values(StrategyUI.EXIT_METHOD_REQUIRES).some((names) => names.includes(name))
                    && StrategyUI.TIME_BASED_METHODS.includes(method)
                    && !this._builderValues.ENTRY_MIN_EPOCH) {
                    this._builderValues.ENTRY_MIN_EPOCH = (defs.ENTRY_MIN_EPOCH || {}).default ?? 390;
                }
                this._builderValues[name] = (def.default !== undefined && def.default !== null)
                    ? def.default
                    : this.emptyValueFor(def);
                select.value = '';
                this.renderBuilderTabs();
            });
            addBox.appendChild(select);
            section.appendChild(addBox);

            if (unused.length === 0) {
                const note = document.createElement('p');
                note.className = 'empty-note';
                note.textContent = 'All supported parameters for this category are in use.';
                section.appendChild(note);
                host.appendChild(section);
                return;
            }

            // Already-assigned rows, grouped by catalog section name and kept in
            // the backend's WhisperTrades-mirrored section order.
            const assignedNames = inCategory.filter(name => used.has(name));
            const bySection = {};
            assignedNames.forEach(name => {
                const sec = (defs[name] || {}).section || 'General';
                (bySection[sec] = bySection[sec] || []).push(name);
            });

            const sectionNames = Object.keys(bySection).sort((a, b) => {
                const ra = sectionRank[a] !== undefined ? sectionRank[a] : Infinity;
                const rb = sectionRank[b] !== undefined ? sectionRank[b] : Infinity;
                if (ra !== rb) return ra - rb;
                return a.localeCompare(b);
            });

            sectionNames.forEach(secName => {
                const block = document.createElement('div');
                block.className = 'param-section';

                if (Object.keys(bySection).length > 1) {
                    const sub = document.createElement('div');
                    sub.className = 'param-section-name';
                    sub.textContent = secName;
                    block.appendChild(sub);
                }

                bySection[secName].forEach(name => {
                    block.appendChild(
                        this.buildParamRow(name, this._builderValues[name], defs[name] || {}, defs[name] || {})
                    );
                });
                section.appendChild(block);
            });

            host.appendChild(section);
        });
    }

    unusedParamsInGroup(group) {
        const defs = this.catalogDefinitions();
        const groups = this.catalogGroups();
        const groupParams = [];
        if (groups[group]) {
            groups[group].sections.forEach(sec => {
                sec.params.forEach(n => groupParams.push(n));
            });
        } else {
            Object.keys(defs).forEach(n => {
                if ((defs[n].group || 'entry') === group) groupParams.push(n);
            });
        }
        return groupParams.filter(n => !Object.prototype.hasOwnProperty.call(this._builderValues, n));
    }

    emptyValueFor(def) {
        const type = def.param_type || 'number';
        if (type === 'boolean') return false;
        if (type === 'select' && def.options && def.options.length) return def.options[0];
        if (type === 'list') return [];
        if (type === 'string') return '';
        return 0;
    }

    buildParamRow(name, value, def) {
        const type = def.param_type || 'number';
        const row = document.createElement('div');
        row.className = 'param-row';
        row.dataset.param = name;

        const head = document.createElement('div');
        head.className = 'param-head';

        const label = document.createElement('label');
        label.className = 'param-label';
        label.textContent = this.paramLabel(name);
        label.title = `${name} â€” ${def.description || ''}`;
        head.appendChild(label);

        // The definition's own category wins: the server whitelists can lag behind
        // a category change (the long call width pair shipped as Custom that way).
        const badgeCategory = (def && def.category === 'whispertrades')
            ? 'whispertrades'
            : (this.paramCatalog && (this.paramCatalog.whispertrades || []).includes(name)
                ? 'whispertrades'
                : 'non_whispertrades');
        const badge = document.createElement('span');
        badge.className = `badge badge-sm badge-${badgeCategory === 'whispertrades' ? 'whispertrades' : 'non-whispertrades'}`;
        badge.textContent = badgeCategory === 'whispertrades' ? 'WT' : 'Custom';
        badge.title = badgeCategory === 'whispertrades'
            ? 'This parameter maps to a WhisperTrades bot setting'
            : 'Computed by this backtester; not a native WhisperTrades setting';
        head.appendChild(badge);
        row.appendChild(head);

        let input;
        if (type === 'boolean') {
            input = document.createElement('select');
            ['true', 'false'].forEach(v => {
                const opt = document.createElement('option');
                opt.value = v;
                opt.textContent = v;
                input.appendChild(opt);
            });
            input.value = String(value === true || value === 'true');
        } else if (name === 'EXIT_METHOD') {
            input = document.createElement('select');
            (def.options || []).forEach(o => {
            const opt = document.createElement('option');
            opt.value = o;
            opt.textContent = this.exitMethodLabel(o);
            input.appendChild(opt);
            });
            input.value = def.options.includes(value) ? value : def.options[0];
            // The related params are captured (not merely shown) when the method
            // changes; other exit methods' params are swapped out so a stale
            // stop schedule can never silently affect the run.
            input.addEventListener('change', () => this.applyExitMethod(input.value));
        } else if (type === 'select' && def.options && def.options.length) {
            input = document.createElement('select');
            def.options.forEach(o => {
                const opt = document.createElement('option');
                opt.value = o;
                opt.textContent = o;
                input.appendChild(opt);
            });
            if (value !== undefined && value !== null && def.options.includes(value)) {
                input.value = value;
            } else {
                input.value = def.options[0];
            }
        } else if (type === 'list') {
            input = document.createElement('input');
            input.type = 'text';
            input.placeholder = 'comma-separated';
            input.value = Array.isArray(value) ? value.join(', ') : (value == null ? '' : String(value));
        } else if (type === 'string' || type === 'graduated') {
            input = document.createElement('input');
            input.type = 'text';
            input.placeholder = type === 'graduated' ? '(30,50),(60,80)' : '';
            input.value = value == null ? '' : String(value);
        } else {
            input = document.createElement('input');
            input.type = 'number';
            if (def.step != null) input.step = String(def.step);
            if (def.min_value != null) input.min = String(def.min_value);
            if (def.max_value != null) input.max = String(def.max_value);
            input.value = value == null ? '' : String(value);
        }
        input.className = 'param-value';
        row.appendChild(input);

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-sm param-remove';
        removeBtn.title = 'Remove parameter';
        removeBtn.textContent = '\u00d7';
        removeBtn.addEventListener('click', () => {
            delete this._builderValues[name];
            this.renderBuilderTabs();
        });
        row.appendChild(removeBtn);

        // Live value capture (keeps _builderValues in sync while editing)
        input.addEventListener('change', () => {
            this._builderValues[name] = this.parseInputValue(input, type, def);
        });

        return row;
    }

    parseInputValue(input, type, def) {
        if (type === 'boolean') {
            return input.value === 'true';
        }
        if (type === 'number') {
            const v = input.value.trim();
            if (v === '') return null;
            const num = parseFloat(v);
            return Number.isFinite(num) ? num : null;
        }
        if (type === 'list') {
            return input.value.split(',').map(s => s.trim()).filter(s => s.length > 0);
        }
        return input.value.trim();
    }

    // Kept for backward compatibility with older callers/tests.
    openParamPicker() { this.openParamPickerDialog(); }

    openParamPickerDialog() {
        const defs = this.catalogDefinitions();
        const names = Object.keys(defs);
        if (names.length === 0) {
            alertModal.show('Parameters', 'No parameters are defined in the catalog.');
            return;
        }
        // Simple prompt-based picker using the dropdown of supported params.
        const opts = names.map(n => `${n} (${this.paramLabel(n)})`).join('\n');
        const pick = prompt('Type a supported parameter name to add:\n\n' + opts);
        if (!pick) return;
        const name = pick.trim();
        if (!defs[name]) {
            alertModal.show('Parameter Error', `Unknown parameter: ${name}\nOnly supported parameters can be added.`);
            return;
        }
        const def = defs[name];
        this._builderValues[name] = (def.default !== undefined && def.default !== null) ? def.default : this.emptyValueFor(def);
        this.renderBuilderTabs();
    }

    /**
     * Legacy API kept for compatibility: renders rows into #paramEditor.
     */
    renderParamEditor(values) {
        this._builderValues = Object.assign({}, values || {});
        const container = document.getElementById('paramEditor');
        if (!container) return;
        container.innerHTML = '';
        const defs = this.catalogDefinitions();
        Object.keys(this._builderValues).forEach(name => {
            container.appendChild(this.buildParamRow(name, this._builderValues[name], defs[name] || {}));
        });
    }

    collectBuilderParams() {
        const params = {};
        Object.keys(this._builderValues).forEach(name => {
            const v = this._builderValues[name];
            if (v === null || v === undefined) return;
            if (typeof v === 'string' && v.trim() === '') return;
            // Never send a param the catalog doesn't know about.
            if (!this.catalogDefinitions()[name]) return;
            params[name] = v;
        });
        return params;
    }

    /** Apply an entry model's defaults to the current builder values. */
    applyModelDefaults(modelKey) {
        const models = (this.signalCatalog && this.signalCatalog.entry_models) || [];
        const model = models.find(m => m.key === modelKey);
        if (!model || !model.defaults) return;
        Object.assign(this._builderValues, model.defaults);
    }

    /**
     * Params that are pure "no gate" sentinels for a model. Injecting them into
     * the builder would both clutter the row list and, worse, flip a strategy's
     * badge to Custom because they're catalogued as non-WhisperTrades.
     */
    static DISABLED_SENTINELS = [
        'VIX_MIN', 'VIX_MAX', 'VOL_MOVE_PCT',
        'IV_RANK_MIN', 'IV_RANK_MAX',
        'GEX_ENABLED', 'GEX_MIN', 'GEX_FROM_CALL_WALL_PCT', 'GEX_FROM_PUT_WALL_PCT',
        'GEX_FROM_FLIP_PCT', 'BETA_WEIGHT_ENABLED',
    ];

    /** Seed the model's real filters without adding disabled sentinels. */
    seedModelFilters(modelKey) {
        this.applyModelDefaults(modelKey);
        StrategyUI.DISABLED_SENTINELS.forEach((key) => {
            delete this._builderValues[key];
        });
    }

    onEntryModelChange() {
        const modelKey = document.getElementById('sbSignalType').value;
        this.seedModelFilters(modelKey);
        this.renderBuilderTabs();
    }

    async validateCurrentBuilder() {
        const resultEl = document.getElementById('validationResult');
        resultEl.innerHTML = 'Validating...';

        try {
            const params = this.collectBuilderParams();
            const strategyId = document.getElementById('sbStrategyId').value.trim() || 'draft';
            const signalType = document.getElementById('sbSignalType').value;
            const structure = (document.getElementById('sbStructure') || {}).value || params.STRUCTURE || 'pcs';
            // The platform validates Starlark, so send the *definition* and let
            // the backend emit the source — a parameter-only stub can never pass.
            const result = await api.validateDefinition({
                strategy_id: strategyId,
                signal_type: signalType,
                structure,
                parameters: params,
            });

            const warnings = (result.warnings || []).join('; ');
            if (result.valid) {
                resultEl.innerHTML = '<span class="validation-ok">Valid Starlark source.'
                    + (result.code_bytes ? ` (${result.code_bytes.toLocaleString()} bytes)` : '')
                    + '</span>'
                    + (warnings ? `<span class="validation-warn">${this.escape(warnings)}</span>` : '');
            } else {
                const detail = (result.errors || []).join('\n');
                resultEl.innerHTML = `<span class="validation-err">${this.escape(detail || 'Invalid Starlark source.')}</span>`;
            }
        } catch (error) {
            resultEl.innerHTML = `<span class="validation-err">Validation failed: ${this.escape(error.message)}</span>`;
        }
    }

    async saveBuilder() {
        const uuid = document.getElementById('sbUuid').value;
        const structure = (document.getElementById('sbStructure') || {}).value || 'pcs';
        const signalType = document.getElementById('sbSignalType').value;
        const params = this.collectBuilderParams();
        // STRUCTURE lives in its own dropdown and stays authoritative.
        if (!params.STRUCTURE) params.STRUCTURE = structure;

        const strategyIdFromInput = document.getElementById('sbStrategyId').value.trim();

        if (!document.getElementById('sbName').value.trim() || !strategyIdFromInput) {
            alertModal.show('Strategy Builder', 'Name and Strategy ID are required.');
            return;
        }

        const config = {
            name: document.getElementById('sbName').value.trim(),
            // Editing keeps the original id: an id change would fork the row and
            // orphan its sweep history.
            strategy_id: this._editingOriginalId || strategyIdFromInput,
            signal_type: signalType,
            parameters: params,
        };

        try {
            if (uuid) {
                await api.updateStrategy(uuid, config);
            } else {
                await api.importStrategies([config]);
            }
            this.closeBuilder();
            await this.loadStrategies();
        } catch (error) {
            alertModal.show('Save Strategy Failed', error.message);
        }
    }

    // ----- View / delete -----

    /**
     * Render the "native" Starlark a trader would paste into the 0dtespx UI:
     * a readable, hand-written-style script in the idiom of
     * strategies/orb_known_working_example.txt (helper-rich, commented), as
     * opposed to the platform-validated generated source.
     */
    renderNativeStarlark(strategy) {
        const p = strategy.parameters || {};
        const structure = p.STRUCTURE || 'pcs';
        const model = strategy.signal_type || 'time';
        const lines = [];
        const push = (s = '') => lines.push(s);

        const windowStart = p.ENTRY_TIME_START || (model === 'orb' ? '10:00' : '09:45');
        const windowEnd = p.ENTRY_TIME_END || '15:59';
        push(`# ${strategy.name || strategy.strategy_id}`);
        push('# Native Starlark for the 0dtespx UI - paste into Research > Strategy code.');
        push('# Mirror of the backtester entry model "' + model + '" on a ' + structure.toUpperCase() + '.');
        push('');
        push(`PLATFORM_ENTRY_WINDOW = {"start": "${windowStart}", "end": "${windowEnd}"}`);
        push('');

        const risk = (name, val, comment) => push(`${name} = ${val}  # ${comment}`);
        // The native script uses WhisperTrades units: deltas 0-1, percents 0-100.
        // Saved rows may hold either the catalog fraction or the whole percent, so
        // both are normalised here before rendering.
        const toDelta = (v) => (Number(v || 0) < 1 ? Number(v || 0) : Number(v || 0) / 100).toFixed(3);
        const toPercent = (v, fallback) => {
            const num = Number(v ?? fallback);
            return (num === 0 ? 0 : num < 1 ? num * 100 : num).toFixed(1);
        };
        risk('SHORT_PUT_DELTA', toDelta(p.SHORT_PUT_DELTA), 'short put delta');
        if (p.DIRECTION === 'call' || p.DIRECTION === 'both') {
            risk('SHORT_CALL_DELTA', toDelta(p.SHORT_CALL_DELTA), 'short call delta');
        }
        risk('SPREAD_WIDTH', Number(p.SPREAD_WIDTH || 5), 'points between short and long');
        risk('PROFIT_TARGET_PCT', toPercent(p.PROFIT_TARGET_PCT, 50), '% of credit/debit banked');
        risk('STOP_LOSS_PCT', toPercent(p.STOP_LOSS_PCT, 200), '% of credit tolerated as loss');
        const method = this.strategyExitMethod(p);
        if (method === 'trailing_profit') {
            risk('ARM_PCT', toPercent(p.ARM_PCT, 20), '% profit that arms the trail');
            risk('TRAIL_PCT', toPercent(p.TRAIL_PCT, 20), '% give-back from peak profit');
        } else if (method === 'trailing_stop') {
            risk('TRAIL_PCT', toPercent(p.TRAIL_PCT, 20), '% give-back from peak profit');
        }
        if (p.VIX_MIN != null && Number(p.VIX_MIN) > 0) risk('VIX_MIN', p.VIX_MIN, 'minimum VIX');
        if (p.VIX_MAX != null && Number(p.VIX_MAX) < 100) risk('VIX_MAX', p.VIX_MAX, 'maximum VIX');
        push('');

        const body = this._nativeBuilderBody(structure, p);
        lines.push(...body);

        const time_based = method === 'graduated_tp' || method === 'graduated_sl';
        if (time_based) {
            const key = method === 'graduated_tp' ? 'GRADUATED_TP' : 'GRADUATED_SL';
            push(`${key} = ${this.graduatedLiteral(p[key])}`);
            // Recorded at the fill so the graduation steps have a minute clock.
            push(`ENTRY_MIN_EPOCH = ${Number(p.ENTRY_MIN_EPOCH ?? 390)}`);
            push('');
        }

        push('def on_session_start(ctx):');
        push('    ctx.state["peak"] = {}');
        push('    ctx.state["armed"] = {}');
        push('    ctx.state["closing"] = {}');
        push('');
        push('def on_order_filled(ctx, order):');
        push('    if order.status != "filled":');
        push('        return');
        push('    for t in ctx.trades():');
        push('        if t.status == "open":');
        push('            rec = ctx.state.get(t.label)');
        push('            if rec == None:');
        push('                rec = {"credit": t.entry_fill_price}');
        push('                ctx.state[t.label] = rec');
        if (time_based) {
            push('            rec["entry_min"] = ENTRY_MIN_EPOCH - ctx.minutes_to_close()');
        }
        push('');
        if (time_based) {
            push('def _minutes_since_entry(ctx, t):');
            push('    rec = ctx.state.get(t.label)');
            push('    if rec == None or rec.get("entry_min") == None:');
            push('        return None');
            push('    return ENTRY_MIN_EPOCH - (ctx.now().hour * 60 + ctx.now().minute) - ctx.minutes_to_close()');
            push('');
        }
        push('def _close(ctx, t, reason):');
        push('    ctx.log("exit", reason=reason, trade=t.label)');
        push('    ctx.close_trade(t, reason)');
        push('');
        push('def _place_target(ctx, t, price):');
        push('    if ctx.state["closing"].get(t.label, False):');
        push('        return');
        push('    legs = []');
        push('    for leg in t.legs:');
        push('        act = "buy to close" if leg.direction == "short" else "sell to close"');
        push('        legs.append(ctx.leg(leg.instrument, act, leg.quantity))');
        push('    o = ctx.take_profit_order(t, legs, price, "debit")');
        push('    if o != None:');
        push('        ctx.state["closing"][t.label] = True');
        push('');
        lines.push(...this._nativeManageBody(p, method));
        push('');
        push('def on_tick(ctx):');
        push('    _manage_open(ctx)');
        push('    if ENTRY_CONDITIONS_ENABLED:');
        push('        ctx.open_trade("' + model + '_trade", build_' + structure + ')');
        push('');
        push('def _manage_open(ctx):');
        push('    for t in ctx.trades():');
        push('        if t.status == "open":');
        push('            _manage(ctx, t)');
        return lines.join('\n') + '\n';
    }

    /** Parse a ``(minutes, %)`` schedule into ``[[minute, pct], ...]``. */
    graduatedPairs(value) {
        if (Array.isArray(value)) {
            return value
                .map((pair) => (Array.isArray(pair) ? pair : String(pair).replace(/[()]/g, '').split(',')))
                .filter((pair) => pair.length === 2 && pair.every((s) => s !== '' && Number.isFinite(Number(s))))
                .map((pair) => [Number(pair[0]), Number(pair[1])]);
        }
        return String(value || '')
            .split('),')
            .map((piece) => piece.replace(/[()\[\]]/g, '').split(',').map((s) => s.trim()))
            .filter((pair) => pair.length === 2 && pair.every((s) => s !== '' && Number.isFinite(Number(s))))
            .map((pair) => [Number(pair[0]), Number(pair[1])]);
    }

    /** Render a ``(minutes, %)`` schedule as a Starlark list literal. */
    graduatedLiteral(value) {
        const pairs = this.graduatedPairs(value);
        return '[' + pairs.map((pair) => `(${pair[0]}, ${pair[1]})`).join(', ') + ']';
    }

    /** The native ``_manage`` body for one exit method. */
    _nativeManageBody(p, method) {
        const out = [];
        const add = (s = '') => out.push(s);
        add('def _manage(ctx, t):');
        add('    if t.status != "open":');
        add('        return');
        add('    rec = ctx.state.get(t.label)');
        add('    if rec == None:');
        add('        return');
        add('    prem = rec.get("credit")');
        add('    if prem == None or ctx.cmp(prem, 0.0) <= 0:');
        add('        return');
        add('    cost = ctx.net_mid(t.legs)');
        add('    profit = prem - cost');
        add('    fraction = profit / prem');

        if (method === 'trailing_profit' || method === 'trailing_stop') {
            const gated = method === 'trailing_profit';
            add('');
            add('    # ' + method + ': track peak profit and close on the give-back');
            add('    if not ctx.state["armed"].get(t.label, False):');
            add('        ctx.state["peak_" + t.label] = fraction');
            if (gated) {
                add('        if ctx.cmp(fraction, ARM_PCT / 100.0) >= 0:');
                add('            ctx.state["armed"][t.label] = True');
            } else {
                add('        ctx.state["armed"][t.label] = True');
            }
            add('    else:');
            add('        _peak = ctx.state["peak_" + t.label]');
            add('        if ctx.cmp(fraction, _peak) > 0:');
            add('            _peak = fraction');
            add('            ctx.state["peak_" + t.label] = fraction');
            add('        if ctx.cmp(fraction, _peak * (1.0 - TRAIL_PCT / 100.0)) <= 0:');
            add('            _close(ctx, t, "' + method + '")');
            add('            return');
            return out;
        }

        if (method === 'graduated_tp') {
            add('');
            add('    # graduated take profit: first schedule step whose minute and profit are met');
            add('    mins = _minutes_since_entry(ctx, t)');
            add('    if mins != None:');
            const tp = this.graduatedPairs(p.GRADUATED_TP);
            const tpLines = [];
            tp.forEach((pair, index) => {
                tpLines.push(`        if ctx.cmp(mins, ${Number(pair[0])}) >= 0 and ctx.cmp(fraction, ${Number(pair[1]) / 100}) >= 0:`);
                tpLines.push(`            _close(ctx, t, "graduated_tp_step_${index + 1}")`);
                tpLines.push('            return');
            });
            add(tpLines.length ? tpLines.join('\n') : '        return');
            return out;
        }

        if (method === 'graduated_sl') {
            add('');
            add('    # graduated stop loss: stop level of the most recent step in force');
            add('    stop = 0.0');
            add('    mins = _minutes_since_entry(ctx, t)');
            add('    if mins != None:');
            const sl = this.graduatedPairs(p.GRADUATED_SL);
            const slLines = [];
            sl.forEach((pair) => {
                slLines.push(`        if ctx.cmp(mins, ${Number(pair[0])}) >= 0:`);
                slLines.push(`            stop = ${Number(pair[1]) / 100}`);
            });
            add(slLines.length ? slLines.join('\n') : '        return');
            add('    if ctx.cmp(fraction, -stop) <= 0:');
            add('        _close(ctx, t, "graduated_stop")');
            add('        return');
            add('');
            add('    _place_target(ctx, t, prem * 0.90)');
            return out;
        }

        add('');
        add('    # standard: fixed stop, then rest a profit-target close');
        add('    if ctx.cmp(fraction, -STOP_LOSS_PCT / 100.0) <= 0:');
        add('        _close(ctx, t, "stop_loss")');
        add('        return');
        add('    if not ctx.state["closing"].get(t.label, False):');
        add('        tick = 0.10 if ctx.cmp(prem, 3.0) >= 0 else 0.05');
        add('        tp = ctx.snap_to_tick(prem * (1.0 - PROFIT_TARGET_PCT / 100.0))');
        add('        if tp > prem - tick:');
        add('            tp = ctx.snap_to_tick(prem - tick)');
        add('        _place_target(ctx, t, tp)');
        return out;
    }

    /** Leg construction for the native view, mirroring the working example. */
    _nativeBuilderBody(structure, p) {
        const out = [];
        const add = (s = '') => out.push(s);
        const toDelta = (v) => (Number(v || 0) < 1 ? Number(v || 0) : Number(v || 0) / 100).toFixed(3);
        const putDelta = toDelta(p.SHORT_PUT_DELTA);
        const callDelta = toDelta(p.SHORT_CALL_DELTA);
        const width = Number(p.SPREAD_WIDTH || 5);

        add('ENTRY_CONDITIONS_ENABLED = True  # flip to False to enter every session unconditionally');
        add('');
        add(`def build_${structure}(ctx):`);
        add('    spx = ctx.spx()');
        add('    if spx == None:');
        add('        return None');

        const guard = (varName, strikeExpr, optType) => {
            add(`    ${varName} = ctx.find_strike_by_delta("${optType}", ${strikeExpr})`);
            add(`    if ${varName} == None:`);
            add('        return None');
        };

        const wing = (varName, optType, shortVar, method, value) => {
            const sign = optType === 'put' ? '-' : '+';
            const cap = Number(p.MAX_SPREAD_WIDTH || 0);
            const byPremium = String(method || 'WIDTH').toUpperCase() === 'PREMIUM';
            if (byPremium) {
                add(`    _t = ${value}`);
                add('    _d = None');
                add('    _c = -1.0');
                add('    for _o in ctx.option_chain():');
                add(`        if _o == None or _o.option_type != "${optType}":`);
                add('            continue');
                add('        if ctx.cmp(_o.mid, _t) > 0:');
                add('            continue');
                add(`        if ctx.cmp(_o.strike, ${shortVar}) ${optType === 'put' ? '>=' : '<='} 0:`);
                add('            continue');
                add(`        _e = ${optType === 'put' ? shortVar + ' - _o.strike' : '_o.strike - ' + shortVar}`);
                add('        if _d == None or ctx.cmp(_e, _d) < 0:');
                add('            _d = _e');
                add('            _c = _o.strike');
                add(`    ${varName} = None`);
                add('    if _c >= 0.0:');
                add(`        ${varName} = _c`);
            } else {
                add(`    ${varName} = ctx.find_strike_at("${optType}", ${shortVar} ${sign} ${value}, True)`);
            }
            if (cap > 0) {
                add(`    if ${varName} == None:`);
                add('        return None');
                add(`    _w = ${optType === 'put' ? shortVar + ' - ' + varName : varName + ' - ' + shortVar}`);
                add(`    if ctx.cmp(_w, ${cap}) > 0:`);
                add(`        ${varName} = ctx.find_strike_at("${optType}", ${shortVar} ${sign} ${cap}, True)`);
            }
            add(`    if ${varName} == None:`);
            add('        return None');
        };

        if (structure === 'pcs' || structure === 'ic' || structure === 'put_debit_spread') {
            guard('short_put', putDelta, 'put');
            wing('long_put', 'put', 'short_put',
                p.LONG_PUT_METHOD, Number(p.LONG_PUT_VALUE ?? p.SPREAD_WIDTH ?? 5));
            add('    sh = ctx.option(short_put, "put")');
            add('    lg = ctx.option(long_put, "put")');
            add('    if sh == None or lg == None:');
            add('        return None');
            add('    credit = sh.mid - lg.mid');
            add('    if ctx.cmp(credit, 0.0) <= 0:');
            add('        return None');
            add('    entry_legs = [');
            add('        ctx.leg(sh, "sell", 1),');
            add('        ctx.leg(lg, "buy", 1),');
            add('    ]');
            add('    return [entry_legs, ctx.snap_to_tick(credit), "credit"]');
        } else if (structure === 'ccs') {
            guard('short_call', callDelta, 'call');
            wing('long_call', 'call', 'short_call',
                p.LONG_CALL_METHOD, Number(p.LONG_CALL_VALUE ?? p.SPREAD_WIDTH ?? 5));
            add('    sh = ctx.option(short_call, "call")');
            add('    lg = ctx.option(long_call, "call")');
            add('    if sh == None or lg == None:');
            add('        return None');
            add('    credit = sh.mid - lg.mid');
            add('    if ctx.cmp(credit, 0.0) <= 0:');
            add('        return None');
            add('    entry_legs = [');
            add('        ctx.leg(sh, "sell", 1),');
            add('        ctx.leg(lg, "buy", 1),');
            add('    ]');
            add('    return [entry_legs, ctx.snap_to_tick(credit), "credit"]');
        } else if (structure === 'short_strangle') {
            guard('short_put', putDelta, 'put');
            guard('short_call', callDelta, 'call');
            add(`    long_put = ctx.find_strike_by_offset("put", ${width * 5})`);
            add(`    long_call = ctx.find_strike_by_offset("call", ${width * 5})`);
            add('    if long_put == None or long_call == None:');
            add('        return None');
            add('    sp = ctx.option(short_put, "put")');
            add('    sc = ctx.option(short_call, "call")');
            add('    lp = ctx.option(long_put, "put")');
            add('    lc = ctx.option(long_call, "call")');
            add('    if sp == None or sc == None or lp == None or lc == None:');
            add('        return None');
            add('    credit = (sp.mid + sc.mid) - (lp.mid + lc.mid)');
            add('    if ctx.cmp(credit, 0.0) <= 0:');
            add('        return None');
            add('    entry_legs = [');
            add('        ctx.leg(sp, "sell", 1), ctx.leg(lp, "buy", 1),');
            add('        ctx.leg(sc, "sell", 1), ctx.leg(lc, "buy", 1),');
            add('    ]');
            add('    return [entry_legs, ctx.snap_to_tick(credit), "credit"]');
        } else {
            add('    body = ctx.atm_strike()');
            add('    if body == None:');
            add('        return None');
            add('    lc = ctx.option(body, "call")');
            add('    lp = ctx.option(body, "put")');
            add('    if lc == None or lp == None:');
            add('        return None');
            add('    net = lc.mid + lp.mid');
            add('    entry_legs = [ctx.leg(lc, "sell", 1), ctx.leg(lp, "sell", 1)]');
            add('    return [entry_legs, ctx.snap_to_tick(net), "credit"]');
        }
        return out;
    }

    showCodeTab(tab) {
        document.querySelectorAll('#starlarkModal .code-tab').forEach(b => {
            b.classList.toggle('active', b.dataset.codeTab === tab);
        });
        const pre = document.getElementById('starlarkCode');
        const meta = document.getElementById('starlarkMeta');
        if (!this._currentStrategy) return;
        if (tab === 'native') {
            pre.textContent = this.renderNativeStarlark(this._currentStrategy);
            meta.textContent = 'Native style: readable WhisperTrades-like Starlark';
        } else {
            pre.textContent = this._currentStrategy.starlark_code || '';
            meta.textContent = 'Platform-validated generator output';
        }
        this._activeCodeTab = tab;
    }

    copyCurrentCode() {
        const text = document.getElementById('starlarkCode').textContent;
        navigator.clipboard.writeText(text).then(
            () => {
                const btn = document.getElementById('copyStarlarkBtn');
                const old = btn.textContent;
                btn.textContent = 'Copied!';
                setTimeout(() => (btn.textContent = old), 1200);
            },
            () => prompt('Copy failed; select and copy manually.', text)
        );
    }

    async viewStrategy(strategyId) {
        try {
            const strategy = await api.getStrategy(strategyId);

            this._currentStrategy = strategy;
            const modal = document.getElementById('starlarkModal');
            if (!modal.querySelector('.code-tab[data-code-tab="generated"]')) return;

            this.showCodeTab('generated');
            document.getElementById('downloadStarlarkBtn').href =
                'data:text/plain;charset=utf-8,' + encodeURIComponent(strategy.starlark_code || '');
            modal.style.display = 'block';

            document.getElementById('closeStarlarkModal').onclick = () => {
                modal.style.display = 'none';
            };
        } catch (error) {
            alertModal.show('Load Strategy Failed', error.message);
        }
    }

    async deleteStrategy(strategyId) {
        if (!(await alertModal.confirm('Delete Strategy', 'Are you sure you want to delete this strategy?'))) {
            return;
        }

        try {
            await api.deleteStrategy(strategyId);
            this.selectedIds.delete(strategyId);
            await this.loadStrategies();
        } catch (error) {
            alertModal.show('Delete Strategy Failed', error.message);
        }
    }

    async deleteAllStrategies() {
        if (this.strategies.length === 0) {
            alertModal.show('Delete All Strategies', 'There are no strategies to delete.');
            return;
        }
        const count = this.strategies.length;
        if (!(await alertModal.confirm(
            'Delete All Strategies',
            `Are you sure you want to delete all ${count} strategies? This cannot be undone.`
        ))) {
            return;
        }

        try {
            await api.deleteAllStrategies();
            this.selectedIds.clear();
            await this.loadStrategies();
        } catch (error) {
            alertModal.show('Delete All Strategies Failed', error.message);
        }
    }

    // ----- Import / export -----

    importStrategies() {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = '.json';

        input.onchange = async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            const reader = new FileReader();
            reader.onload = async (e) => {
                try {
                    const data = JSON.parse(e.target.result);
                    const result = await api.importStrategies(data.strategies || data);

                    if (result.errors && result.errors.length > 0) {
                        alertModal.show('Import Strategies', `Imported ${result.imported} strategies with errors:\n${result.errors.join('\n')}`);
                    } else {
                        alertModal.show('Import Strategies', `Successfully imported ${result.imported} strategies`);
                    }

                    await this.loadStrategies();
                } catch (error) {
                    alertModal.show('Import Strategies Failed', error.message);
                }
            };

            reader.readAsText(file);
        };

        input.click();
    }

    exportStrategies() {
        if (this.strategies.length === 0) {
            alertModal.show('Strategy Library', 'No strategies to export');
            return;
        }

        const dataStr = JSON.stringify({ strategies: this.strategies }, null, 2);
        const dataBlob = new Blob([dataStr], { type: 'application/json' });
        const url = URL.createObjectURL(dataBlob);

        const link = document.createElement('a');
        link.href = url;
        link.download = `strategies_export_${Date.now()}.json`;
        link.click();

        URL.revokeObjectURL(url);
    }

    // ----- Sweep ranges (min / max / increment) -----

    /**
     * Collect sweepable parameters from the selected strategies and render
     * min/max/increment rows in the sweep builder panel.
     */
    refreshSweepRanges() {
        const panel = document.getElementById('sweepRanges');
        if (!panel) return;

        const defs = this.catalogDefinitions();
        const selected = this.getSelectedStrategies();

        // Union of sweepable param names across selected strategies
        const names = new Set();
        selected.forEach(strategy => {
            const params = strategy.parameters || {};
            Object.keys(params).forEach(name => {
                const def = defs[name];
                // DAYS_OF_WEEK is always sweepable: WhisperTrades runs a bot on a
                // chosen set of weekdays, and sweeping that set is the natural
                // way to compare them.
                if (name === 'DAYS_OF_WEEK') { names.add(name); return; }
                if (def && (def.sweep_min != null && def.sweep_max != null)) {
                    names.add(name);
                } else if (def && Array.isArray(def.sweep_values) && def.sweep_values.length) {
                    names.add(name);
                }
            });
        });

        panel.innerHTML = '';
        this._sweepRangeInputs = this._sweepRangeInputs || {};

        if (names.size === 0) {
            panel.innerHTML = '<p class="empty-note">Select strategies with sweepable parameters (numeric params with sweep ranges) to define min / max / increment.</p>';
            return;
        }

        const header = document.createElement('div');
        header.className = 'sweep-ranges-header';
        header.innerHTML = `
            <span class="sweep-range-name">Parameter</span>
            <span class="sweep-range-field">Min</span>
            <span class="sweep-range-field">Max</span>
            <span class="sweep-range-field">Increment</span>
            <span class="sweep-range-field">Values</span>
        `;
        panel.appendChild(header);

        Array.from(names).sort().forEach(name => {
            const def = defs[name] || {};
            const row = document.createElement('div');
            row.className = 'sweep-range-row';
            row.dataset.param = name;

            const label = document.createElement('span');
            label.className = 'sweep-range-name';
            label.textContent = this.paramLabel(name);
            label.title = name;
            row.appendChild(label);

            const prev = this._sweepRangeInputs[name] || {};
            const sMin = prev.min != null ? prev.min : (def.sweep_min != null ? def.sweep_min : '');
            const sMax = prev.max != null ? prev.max : (def.sweep_max != null ? def.sweep_max : '');
            const sStep = prev.increment != null ? prev.increment : (def.sweep_step != null ? def.sweep_step : '');
            const sVals = prev.values || (Array.isArray(def.sweep_values) ? def.sweep_values.join(', ') : '');

            const mk = (cls, value, placeholder) => {
                const input = document.createElement('input');
                input.type = 'number';
                input.step = 'any';
                input.className = cls;
                input.placeholder = placeholder;
                if (value !== '' && value != null) input.value = value;
                return input;
            };

            const minInput = mk('sweep-min', sMin, def.sweep_min != null ? def.sweep_min : 'min');
            const maxInput = mk('sweep-max', sMax, def.sweep_max != null ? def.sweep_max : 'max');
            const stepInput = mk('sweep-increment', sStep, def.sweep_step != null ? def.sweep_step : 'step');

            const valuesInput = document.createElement('input');
            valuesInput.type = 'text';
            valuesInput.className = 'sweep-values';
            valuesInput.placeholder = 'a, b, c';
            if (sVals) valuesInput.value = sVals;

            row.appendChild(minInput);
            row.appendChild(maxInput);
            row.appendChild(stepInput);
            row.appendChild(valuesInput);

            const persist = () => {
                const entry = this._sweepRangeInputs[name] || {};
                const parseNum = (el) => {
                    const v = el.value.trim();
                    if (v === '') { delete entry[el.dataset.key]; return; }
                    const n = parseFloat(v);
                    if (Number.isFinite(n)) entry[el.dataset.key] = n;
                };
                minInput.dataset.key = 'min'; maxInput.dataset.key = 'max'; stepInput.dataset.key = 'increment';
                parseNum(minInput); parseNum(maxInput); parseNum(stepInput);
                const vals = valuesInput.value.split(',').map(s => s.trim()).filter(s => s.length > 0);
                if (vals.length) {
                    entry.values = vals.map(v => {
                        const n = parseFloat(v);
                        return Number.isFinite(n) ? n : v;
                    });
                } else {
                    delete entry.values;
                }
                if (Object.keys(entry).length) {
                    this._sweepRangeInputs[name] = entry;
                } else {
                    delete this._sweepRangeInputs[name];
                }
                this.updateTotalCombinations();
            };

            [minInput, maxInput, stepInput, valuesInput].forEach(el => el.addEventListener('change', persist));

            panel.appendChild(row);
        });

        this.updateTotalCombinations();
    }

    /**
     * Build the parameter ranges consumed by each sweep optimizer:
     * { param_name: {min, max, increment, values}, ... }
     */
    getSweepRanges() {
        const out = {};
        const inputs = this._sweepRangeInputs || {};
        const ranges = {};

        // Anything the user explicitly typed wins.
        Object.keys(inputs).forEach(name => {
            const entry = inputs[name];
            const filtered = {};
            ['min', 'max', 'increment'].forEach(k => {
                if (entry[k] != null && Number.isFinite(entry[k])) filtered[k] = entry[k];
            });
            if (Array.isArray(entry.values) && entry.values.length) filtered.values = entry.values;
            if (Object.keys(filtered).length) {
                out[name] = filtered;
                ranges[name] = filtered;
            }
        });

        // Otherwise fall back to something meaningful: the union of parameters
        // that are actually swept by the selected strategies, using each
        // strategy's sweep metadata. Without this an empty range set makes the
        // backend fall back to the whole catalog (thousands of combinations).
        const defs = this.catalogDefinitions();
        for (const s of this.getSelectedStrategies()) {
            Object.keys(s.parameters || {}).forEach(name => {
                if (out[name]) return;
                const meta = s.parameters[name];
                if (!meta || typeof meta !== 'object') return;
                const sw = meta.sweep;
                if (!sw || sw.enabled === false) return;
                if (Array.isArray(sw.values) && sw.values.length) { out[name] = { values: sw.values }; return; }
                if (sw.min != null && sw.max != null) {
                    out[name] = { min: sw.min, max: sw.max, increment: sw.increment ?? 1 };
                    return;
                }
                const d = defs[name];
                if (d && d.sweep_min != null && d.sweep_max != null) {
                    out[name] = { min: d.sweep_min, max: d.sweep_max, increment: d.sweep_step ?? 1 };
                }
            });
        }
        return out;
    }

    /**
     * Count the number of grid combinations from the current sweep ranges.
     */
    countSweepCombinations() {
        const defs = this.catalogDefinitions();
        const ranges = this.getSweepRanges();
        let combos = 1;
        Object.keys(ranges).forEach(name => {
            const entry = ranges[name];
            let n = 1;
            if (Array.isArray(entry.values) && entry.values.length) {
                n = entry.values.length;
            } else if (entry.min != null && entry.max != null && entry.increment) {
                n = Math.max(1, Math.round((entry.max - entry.min) / entry.increment) + 1);
            } else {
                const def = defs[name] || {};
                if (def.sweep_min != null && def.sweep_max != null && def.sweep_step) {
                    n = Math.max(1, Math.round((def.sweep_max - def.sweep_min) / def.sweep_step) + 1);
                }
            }
            combos *= n;
        });
        return combos;
    }

    escape(str) {
        const A = String.fromCharCode("38");
        const map = {};
        map["38"] = A + "amp;";
        map["60"] = A + "lt;";
        map["62"] = A + "gt;";
        map["34"] = A + "quot;";
        map["39"] = A + "#39;";
        const re = /[&<>'"]/g;
        return String(str ?? '').replace(re, (c) => map[c.charCodeAt(0)] || c);
    }

    updateTotalCombinations() {
        const display = document.getElementById('totalCombinations');
        if (!display) return;

        const combos = this.countSweepCombinations();
        display.textContent = combos.toLocaleString();
    }
}

const strategyUI = new StrategyUI();