/**
 * Strategy library UI: browse, select, build, edit, import, export strategies
 *
 * The builder is organized in Entry / Exit & Risk / Position sections, driven
 * by the catalog returned from GET /api/params/catalog:
 *   { groups: {entry: {label, sections:[{name, params}]}}, definitions: {...} }
 * Parameters are added only from a dropdown of supported params (no free text),
 * so users can never invent options the backtester cannot run.
 *
 * Invariants (see .audit/contracts/CONTRACT.md):
 * - Opening a saved strategy never changes it. The builder shows the stored
 *   parameters exactly; Save without edits sends the same parameters back.
 *   Defaults are seeded only into a NEW strategy or on an explicit user action
 *   (choosing an entry model, a structure or an exit method).
 * - A select never displays one value while holding another.
 * - STRUCTURE is mandatory and never silently defaulted.
 * - The only Starlark shown is the backend generator's output.
 */

class StrategyUI {
    constructor() {
        this.strategies = [];
        this.paramCatalog = null;
        this.signalCatalog = null;
        this.selectedIds = new Set(); // strategy UUIDs selected for sweeps
        this._builderValues = {};      // param name -> value for the open builder
        this._builderMode = null;      // 'new' | 'edit'
        this._editingStrategy = null;  // deep copy of the saved row being edited
        this._currentModel = null;     // entry model whose defaults are seeded (new strategies)
        this._lastStructure = null;    // structure whose legs are still in _builderValues
        this._builderNotices = [];     // [{level, text}] shown above the parameter editor
        this._previewCode = null;      // last generated Starlark shown in the builder
        this._sweepState = {};         // param -> sweep row state (survives re-renders)
        this._blobUrls = {};           // element id -> object URL (revoked on replace)
        this.dataSource = null;        // 'live' | 'mock' (from /api/health)
        this._fieldSeq = 0;            // unique ids for label -> control links
        this._showAllSelected = false; // sweep card: list every selected strategy, not the first 12
        // strategy UUID -> generator warnings from the last import (GET
        // /api/strategies does not carry them); dropped when the strategy is saved.
        this.importWarnings = new Map();
        // Modal checklist that stages edits to selectedIds (strategy_picker.js).
        this.picker = typeof StrategyPicker !== 'undefined' ? new StrategyPicker(this) : null;
    }

    /** A document-unique id for a generated form control (for <label for>). */
    nextFieldId(prefix, name) {
        this._fieldSeq += 1;
        return `${prefix}-${String(name).replace(/[^A-Za-z0-9_-]/g, '_')}-${this._fieldSeq}`;
    }

    /**
     * Give a parameter row's control its accessible name: the row's <label>
     * points at it, and its remove button says which parameter it removes.
     */
    labelParamControls(row, input, removeBtn, name) {
        const text = this.paramLabel(name);
        input.id = this.nextFieldId('param', name);
        const label = row.querySelector('.param-head .param-label');
        if (label && label.tagName === 'LABEL') {
            label.htmlFor = input.id;
        } else {
            input.setAttribute('aria-label', text);
        }
        if (removeBtn) removeBtn.setAttribute('aria-label', `Remove ${text}`);
    }

    async init() {
        // The backend plan counts the cache, which changes without the form
        // changing: a sweep finished or was deleted, runs were deleted or
        // imported (cache:changed from Results), a strategy was saved,
        // deleted or imported (loadStrategies). The plan is asked again then;
        // while sweeps store results, and when the tab is shown again, a plan
        // older than PLAN_REFRESH_MS is asked again too.
        document.addEventListener('runs:changed', (e) => {
            const d = (e && e.detail) || {};
            if ((d.finished && d.finished.length) || (d.deleted && d.deleted.length)) {
                this.invalidateServerPlan();
            } else if (d.batchIds && d.batchIds.length && this.serverPlanIsOld()) {
                this.invalidateServerPlan();
            }
        });
        document.addEventListener('cache:changed', () => this.invalidateServerPlan());
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && this.serverPlanIsOld()) this.invalidateServerPlan();
        });
        // Whether the backend serves the plan preview is known before the
        // first plan (the "checking the cache" line needs it); an older
        // backend without it keeps the form's own estimate, silently.
        if (typeof api !== 'undefined' && typeof api.hasEndpoint === 'function') {
            api.hasEndpoint('/api/sweeps/plan', 'post').then((served) => {
                // null: the schema could not be read; the first plan request finds out.
                if (this._planEndpoint === undefined && served !== null) this._planEndpoint = !!served;
            }).catch(() => {});
        }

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
        } catch (error) {
            console.error('Failed to load signal catalog:', error);
        }
        this.populateSignalTypeSelect();

        // Load existing strategies
        await this.loadStrategies();

        // The library list fits the window below its top (it scrolls inside).
        let fitTimer = null;
        window.addEventListener('resize', () => {
            clearTimeout(fitTimer);
            fitTimer = setTimeout(() => this.fitLibraryList(), 120);
        });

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

        // Builder modal: its close button, Esc and the backdrop go through
        // requestCloseBuilder() (wired by modalManager), which asks before
        // discarding unsaved edits.
        document.getElementById('sbSignalType').addEventListener('change', () => {
            this.onEntryModelChange();
        });
        document.getElementById('sbStructure').addEventListener('change', () => {
            const value = document.getElementById('sbStructure').value;
            this.clearServerChecks('_structure');
            this.applyStructure(value, this._builderValues.STRUCTURE);
        });
        const idInput = document.getElementById('sbStrategyId');
        idInput.addEventListener('input', () => {
            this.clearServerChecks('_strategy_id');
            this.renderFieldMessages();
            this.updateStrategyIdHint();
            this.markPreviewStale();
        });
        document.getElementById('sbName').addEventListener('input', () => {
            this.clearServerChecks('_name');
            this.renderFieldMessages();
            this.markPreviewStale();
        });

        const copyBtn = document.getElementById('copyStarlarkBtn');
        if (copyBtn) copyBtn.addEventListener('click', () => this.copyText('starlarkCode', copyBtn));
        document.getElementById('validateStrategyBtn').addEventListener('click', () => {
            this.validateCurrentBuilder({ showCode: false });
        });
        const previewBtn = document.getElementById('previewStrategyCodeBtn');
        if (previewBtn) {
            previewBtn.addEventListener('click', () => this.validateCurrentBuilder({ showCode: true }));
        }
        const copyBuilderBtn = document.getElementById('copyBuilderCodeBtn');
        if (copyBuilderBtn) {
            copyBuilderBtn.addEventListener('click', () => this.copyText('builderCode', copyBuilderBtn));
        }
        const hideBuilderBtn = document.getElementById('hideBuilderCodeBtn');
        if (hideBuilderBtn) {
            hideBuilderBtn.addEventListener('click', () => {
                const panel = document.getElementById('builderCodePanel');
                if (panel) panel.hidden = true;
            });
        }
        const exactBtn = document.getElementById('entryModeExactBtn');
        const windowBtn = document.getElementById('entryModeWindowBtn');
        if (exactBtn) exactBtn.addEventListener('click', () => this.setEntryMode('exact'));
        if (windowBtn) windowBtn.addEventListener('click', () => this.setEntryMode('window'));
        document.getElementById('strategyBuilderForm').addEventListener('submit', (e) => {
            e.preventDefault();
            this.saveBuilder();
        });

        // Sweep selection: the "1. Strategies" card and its picker modal.
        this.wireSelectionCard();

        // The plan line under the counter depends on mode and budget too.
        ['sweepMode', 'budgetPct'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) {
                el.addEventListener('input', () => this.updateTotalCombinations());
                el.addEventListener('change', () => this.updateTotalCombinations());
            }
        });

        this.updateSelectionCount();
    }

    /** Record whether the backend runs against the live platform or the offline mock. */
    setDataSource(mode) {
        this.dataSource = mode === 'mock' || mode === 'live' ? mode : null;
    }

    async loadStrategies() {
        try {
            this.strategies = await api.listStrategies();
            this._libraryVersion = (this._libraryVersion || 0) + 1;
            this.renderStrategies();
            this.renderSelectionList();
            this.updateSummary();
            // A saved, deleted or imported strategy has new code (or none):
            // the backend plan's cache counts no longer hold.
            this.invalidateServerPlan();
        } catch (error) {
            console.error('Failed to load strategies:', error);
        }
    }

    // ----- Small helpers -----

    static clone(value) {
        return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
    }

    static sameValue(a, b) {
        return JSON.stringify(a) === JSON.stringify(b);
    }

    static isTruthy(value) {
        if (value === true || value === 1) return true;
        return typeof value === 'string' && value.trim().toLowerCase() === 'true';
    }

    /**
     * A gate setting is active, as the backend reads it
     * (entrymodels._switched_on): true, a non-zero number, or text that is
     * not an "off" word ('', '0', 'false', 'off', 'no', 'none') nor zero.
     */
    static switchedOn(value) {
        if (value === null || value === undefined) return false;
        if (typeof value === 'boolean') return value;
        if (typeof value === 'number') return value !== 0;
        const text = String(value).trim().toLowerCase();
        if (['', '0', 'false', 'off', 'no', 'none'].includes(text)) return false;
        const n = Number(text);
        return Number.isNaN(n) ? true : n !== 0;
    }

    /** Letters, digits, underscores and dashes only (enforced; the form is novalidate). */
    static STRATEGY_ID_PATTERN = /^[A-Za-z0-9_-]+$/;

    // ----- Library card grid -----

    renderStrategies() {
        const container = document.getElementById('strategyList');
        container.innerHTML = '';

        const searchEl = document.getElementById('strategySearch');
        const query = searchEl ? searchEl.value.trim().toLowerCase() : '';
        const filtered = query
            ? this.strategies.filter(s =>
                String(s.name || '').toLowerCase().includes(query) ||
                String(s.strategy_id || '').toLowerCase().includes(query) ||
                String(s.signal_type || '').toLowerCase().includes(query) ||
                this.selectionMeta(s).modelLabel.toLowerCase().includes(query))
            : this.strategies;

        if (filtered.length === 0) {
            const p = document.createElement('p');
            p.className = 'empty-note';
            p.textContent = this.strategies.length && query
                ? `No strategies match "${searchEl.value.trim()}".`
                : 'No strategies yet. Create one with "New Strategy" or import a JSON file.';
            container.appendChild(p);
            return;
        }

        filtered.forEach(strategy => {
            const card = document.createElement('div');
            card.className = 'strategy-card';
            card.dataset.id = strategy.id;

            const badges = this.getStrategyBadges(strategy);
            const structure = (strategy.parameters || {}).STRUCTURE;
            const structureText = structure ? this.structureLabel(structure) : 'no structure set';
            const prov = this.provenanceOf(strategy);
            const meta = this.selectionMeta(strategy);
            const rawModel = String(strategy.signal_type ?? '');
            const modelTitle = rawModel && rawModel !== meta.modelLabel ? `Entry model: ${rawModel}` : 'Entry model';

            card.innerHTML = `
                <h4 title="${this.escape(strategy.name)}">${this.escape(strategy.name)}</h4>
                <p>id: ${this.escape(strategy.strategy_id)} | <span class="strategy-model" title="${this.escape(modelTitle)}">${this.escape(meta.modelLabel)}</span> | ${this.escape(structureText)}</p>
                ${prov.sourceText ? `<p class="strategy-source" title="${this.escape(prov.sourceTitle)}">Source: ${this.escape(prov.sourceText)}</p>` : ''}
                <div class="strategy-badges">${badges}</div>
                <div class="strategy-card-actions">
                    <button class="btn btn-sm" onclick="strategyUI.viewStrategy('${this.escape(strategy.id)}')">Code</button>
                    <button class="btn btn-sm" onclick="strategyUI.openBuilder('${this.escape(strategy.id)}')">Edit</button>
                    <button class="btn btn-sm btn-danger" onclick="strategyUI.deleteStrategy('${this.escape(strategy.id)}')">Delete</button>
                </div>
            `;
            const warned = this.importWarnings.get(strategy.id);
            if (warned && warned.length) {
                const chip = document.createElement('span');
                chip.className = 'badge badge-warn badge-import-warning';
                chip.tabIndex = 0;
                chip.textContent = `${warned.length} warning${warned.length === 1 ? '' : 's'}`;
                chip.title = `Generator warnings from the last import (shown until the strategy is saved again):\n- ${warned.join('\n- ')}`;
                chip.setAttribute('aria-label', chip.title);
                card.querySelector('.strategy-badges').appendChild(chip);
            }
            if (prov.unsupported.length) {
                const { badge, popover } = this.unsupportedBadge(strategy, prov);
                card.querySelector('.strategy-badges').appendChild(badge);
                card.querySelector('.strategy-badges').after(popover);
            }

            container.appendChild(card);
        });
        this.fitLibraryList();
    }

    /**
     * Height of the library's scroll region: from where it starts (page
     * scrolled to the top) to the bottom of the window, so the whole region,
     * its last row included, is in view without scrolling the page first.
     * Never below MIN_LIBRARY_HEIGHT nor above 900 px.
     */
    fitLibraryList() {
        // After the current layout pass (a banner or notice above may just have appeared).
        if (this._fitFrame) return;
        const run = () => {
            this._fitFrame = null;
            const list = document.getElementById('strategyList');
            if (!list || !list.getClientRects().length) return;
            const top = list.getBoundingClientRect().top + window.scrollY;
            const room = window.innerHeight - top - 16;
            const height = Math.round(Math.max(StrategyUI.MIN_LIBRARY_HEIGHT, Math.min(900, room)));
            list.style.setProperty('--library-max-height', `${height}px`);
        };
        this._fitFrame = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(run) : setTimeout(run, 0);
    }

    static MIN_LIBRARY_HEIGHT = 300;

    // ----- Provenance (schema 2.0: source, unsupported, notes) -----

    /**
     * Where a definition comes from and what of its source the platform
     * cannot express. ``source`` is {doc, section, quote, traceable} or plain
     * text; ``unsupported`` a list of strings; ``notes`` text. All optional.
     * A source object that is not traceable (``traceable: false``, or neither
     * doc nor section) is shown as such (``untraceable``), never left out.
     */
    provenanceOf(strategy) {
        const s = strategy || {};
        const out = {
            sourceText: '', sourceTitle: '', doc: '', section: '', quote: '',
            untraceable: false, unsupported: [], notes: '',
        };
        const src = s.source;
        if (typeof src === 'string' && src.trim()) {
            out.sourceText = src.trim();
            out.sourceTitle = src.trim();
        } else if (src && typeof src === 'object') {
            out.doc = typeof src.doc === 'string' ? src.doc : '';
            out.section = typeof src.section === 'string'
                ? src.section.replace(/^#+\s*/, '').replace(/`/g, '').trim() : '';
            out.quote = typeof src.quote === 'string' ? src.quote : '';
            const file = out.doc ? out.doc.split(/[\\/]/).pop() : '';
            out.sourceText = [file, out.section].filter(Boolean).join(' \u00a7 ');
            out.sourceTitle = [out.doc, out.section, out.quote ? `"${out.quote}"` : ''].filter(Boolean).join('\n');
            if (src.traceable === false || (!out.doc.trim() && !out.section)) {
                out.untraceable = true;
                out.doc = '';
                out.section = '';
                out.sourceText = StrategyUI.UNTRACEABLE_SOURCE;
                out.sourceTitle = 'This definition has no traceable source document or section; its notes say where it comes from.';
            }
        }
        if (Array.isArray(s.unsupported)) {
            out.unsupported = s.unsupported.filter(x => x !== null && x !== undefined && String(x).trim())
                .map(x => (typeof x === 'string' ? x : JSON.stringify(x)));
        } else if (typeof s.unsupported === 'string' && s.unsupported.trim()) {
            out.unsupported = [s.unsupported.trim()];
        }
        if (typeof s.notes === 'string') out.notes = s.notes.trim();
        return out;
    }

    /**
     * The unsupported lines of a definition in two groups by why they are
     * left out: what the 0dtespx platform cannot do (no daily history, no
     * naked shorts...) and what this generator does not build; anything
     * else last. [{key, title, items}], empty groups left out.
     */
    static unsupportedGroups(items) {
        const groups = [
            { key: 'platform', title: 'Not available on the 0dtespx platform', test: /not available on the 0dtespx platform|platform (cannot|has no|exposes no)/i, items: [] },
            { key: 'generator', title: 'Not supported by this generator', test: /not supported by this generator|generator (cannot|does not)/i, items: [] },
            { key: 'other', title: 'Other settings left out', test: /.*/, items: [] },
        ];
        (items || []).forEach((item) => {
            const g = groups.find(x => x.test.test(String(item)));
            g.items.push(String(item));
        });
        return groups.filter(g => g.items.length).map(({ key, title, items: list }) => ({ key, title, items: list }));
    }

    /** The grouped unsupported list as tooltip text. */
    static unsupportedTitle(items) {
        const groups = StrategyUI.unsupportedGroups(items);
        return `Left out of this definition (${(items || []).length}): source settings it cannot express\n`
            + groups.map(g => `${g.title} (${g.items.length}):\n- ${g.items.join('\n- ')}`).join('\n');
    }

    /**
     * "N unsupported" warning badge: hover shows the list (title), click or
     * Enter opens it as a panel. The panel is part of the card's flow (between
     * the badges and the actions), so it never covers the card's own buttons
     * or a neighbouring card and is never clipped by the scrolling list. Esc,
     * a second click or a click anywhere outside the panel closes it.
     * Returns {badge, popover}; the caller places the popover in the card.
     */
    unsupportedBadge(strategy, prov) {
        const wrap = document.createElement('span');
        wrap.className = 'unsupported-wrap';
        const n = prov.unsupported.length;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'badge badge-warn badge-unsupported';
        btn.textContent = `${n} unsupported`;
        const popId = this.nextFieldId('unsupported', strategy.strategy_id || strategy.id);
        btn.setAttribute('aria-expanded', 'false');
        btn.setAttribute('aria-controls', popId);
        btn.title = StrategyUI.unsupportedTitle(prov.unsupported);
        const pop = document.createElement('div');
        pop.className = 'unsupported-popover';
        pop.id = popId;
        pop.hidden = true;
        pop.setAttribute('role', 'region');
        pop.setAttribute('aria-label', `Unsupported settings of ${strategy.name || strategy.strategy_id}`);
        const head = document.createElement('p');
        head.className = 'unsupported-head';
        head.textContent = `Left out of this definition (${n}): source setting${n === 1 ? '' : 's'} it cannot express`;
        pop.appendChild(head);
        StrategyUI.unsupportedGroups(prov.unsupported).forEach((g) => {
            const sub = document.createElement('p');
            sub.className = `unsupported-group unsupported-group-${g.key}`;
            sub.textContent = `${g.title} (${g.items.length}):`;
            const ul = document.createElement('ul');
            ul.dataset.group = g.key;
            g.items.forEach((item) => {
                const li = document.createElement('li');
                li.textContent = item;
                ul.appendChild(li);
            });
            pop.append(sub, ul);
        });
        const close = () => {
            pop.hidden = true;
            btn.setAttribute('aria-expanded', 'false');
            document.removeEventListener('click', outside, true);
        };
        // Any click outside the panel itself closes it (the badge toggles it).
        // It closes on the click, not on the press: the panel is in the card's
        // flow, and closing between press and release would move the button
        // under the pointer, so the click would be lost. The clicked control
        // still gets its click.
        const outside = (e) => {
            if (pop.contains(e.target) || btn.contains(e.target)) return;
            close();
        };
        btn.addEventListener('click', () => {
            if (!pop.hidden) { close(); return; }
            document.querySelectorAll('.unsupported-popover:not([hidden])').forEach((p) => {
                p.hidden = true;
                const b = document.querySelector(`[aria-controls="${p.id}"]`);
                if (b) b.setAttribute('aria-expanded', 'false');
            });
            pop.hidden = false;
            btn.setAttribute('aria-expanded', 'true');
            document.addEventListener('click', outside, true);
            // A card in the last visible row scrolls the list so the panel shows.
            if (typeof pop.scrollIntoView === 'function') pop.scrollIntoView({ block: 'nearest' });
        });
        const onEscape = (e) => {
            if (e.key === 'Escape' && !pop.hidden) {
                e.stopPropagation();
                close();
                btn.focus();
            }
        };
        wrap.addEventListener('keydown', onEscape);
        pop.addEventListener('keydown', onEscape);
        wrap.appendChild(btn);
        return { badge: wrap, popover: pop };
    }

    /** Read-only provenance block (builder and code view): Source, unsupported list, notes. */
    renderProvenance(hostId, strategy) {
        const host = document.getElementById(hostId);
        if (!host) return;
        host.innerHTML = '';
        const prov = strategy ? this.provenanceOf(strategy) : null;
        if (!prov || (!prov.sourceText && !prov.unsupported.length && !prov.notes)) {
            host.hidden = true;
            return;
        }
        const el = (tag, cls, text) => {
            const node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text !== undefined) node.textContent = text;
            return node;
        };
        if (prov.untraceable) {
            const p = el('p', 'provenance-source provenance-untraceable');
            p.title = prov.sourceTitle;
            p.append(el('strong', '', 'Source: '), el('span', '', prov.sourceText));
            host.appendChild(p);
        } else if (prov.sourceText) {
            const p = el('p', 'provenance-source');
            // The document's name and section; its folder path is in the tooltip.
            const doc = el('span', 'provenance-doc', prov.doc ? prov.doc.split(/[\\/]/).pop() : prov.sourceText);
            if (prov.doc) doc.title = prov.doc;
            p.append(el('strong', '', 'Source: '), doc);
            if (prov.section) p.append(el('span', 'provenance-section', ` \u00a7 ${prov.section}`));
            host.appendChild(p);
            // A quoted line of code or JSON ('"id": "orb_vix_pcs_v1",') is a
            // technical detail, kept with the technical notes below.
            if (prov.quote && !StrategyUI.isTechnicalText(prov.quote)) host.appendChild(el('blockquote', 'provenance-quote', prov.quote));
        }
        if (prov.unsupported.length) {
            const n = prov.unsupported.length;
            const box = el('div', 'provenance-unsupported');
            box.appendChild(el('p', 'provenance-label',
                `Left out of this definition (${n}): source setting${n === 1 ? '' : 's'} it cannot express`));
            StrategyUI.unsupportedGroups(prov.unsupported).forEach((g) => {
                box.appendChild(el('p', `provenance-group provenance-group-${g.key}`, `${g.title} (${g.items.length}):`));
                const ul = el('ul', 'provenance-list');
                ul.dataset.group = g.key;
                g.items.forEach(item => ul.appendChild(el('li', '', item)));
                box.appendChild(ul);
            });
            host.appendChild(box);
        }
        // Notes written for users are shown; notes for developers (file
        // paths, NAME=value tokens, JSON, contract references) and a quoted
        // code line are kept behind a "Technical notes" disclosure.
        const technical = prov.notes && StrategyUI.isTechnicalText(prov.notes);
        if (prov.notes && !technical) {
            const p = el('p', 'provenance-notes');
            p.append(el('strong', '', 'Notes: '), el('span', '', prov.notes));
            host.appendChild(p);
        }
        const techQuote = prov.quote && StrategyUI.isTechnicalText(prov.quote) ? prov.quote : '';
        if (technical || techQuote) {
            const box = el('details', 'provenance-technical');
            box.appendChild(el('summary', '', 'Technical notes (from the library file, for developers)'));
            if (technical) box.appendChild(el('p', 'provenance-notes provenance-notes-technical', prov.notes));
            if (techQuote) {
                const q = el('p', 'provenance-quote-technical');
                q.append(el('span', '', 'Quoted from the source document: '), el('code', '', techQuote));
                box.appendChild(q);
            }
            if (prov.doc) box.appendChild(el('p', 'provenance-doc-path', `Document: ${prov.doc}`));
            host.appendChild(box);
        }
        host.hidden = false;
    }

    /**
     * Whether library text is written for developers rather than users: a
     * file path, NAME=value or other internal tokens, a JSON line, a ".."
     * range of setting names, or a contract reference.
     */
    static isTechnicalText(text) {
        const t = String(text || '');
        return /(?:^|[\s(])[\w.-]+\/[\w./-]+\.(?:md|star|py|json|js|txt)\b/.test(t)
            || /\b[\w-]+\.(?:star|py|json|js)\b/.test(t)
            || /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\s*=/.test(t)
            || /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\.\./.test(t)
            || /\bX_[A-Z_]+\b/.test(t)
            || /"[\w-]+"\s*:/.test(t)
            || /\bper the contract\b/i.test(t);
    }

    /** Source line of a definition whose source object is not traceable. */
    static UNTRACEABLE_SOURCE = 'none (not traceable; see notes)';

    // ----- Sweep selection: "1. Strategies" card -----
    //
    // this.selectedIds is the committed selection and the only source of the
    // sweep's strategy_ids. The picker modal stages edits and commits them via
    // commitSelection(); the card's x buttons and Clear commit directly. Every
    // committed change runs updateSelectionCount() and refreshSweepRanges().

    /** Rows the card lists before "Show all N". */
    static SELECTED_PREVIEW = 12;

    wireSelectionCard() {
        const choose = document.getElementById('chooseStrategiesBtn');
        if (choose) choose.addEventListener('click', () => this.openStrategyPicker());
        const library = document.getElementById('openLibraryFromSelection');
        if (library) library.addEventListener('click', () => this.goToStrategyLibrary());

        const clear = document.getElementById('clearStrategySelection');
        if (clear) {
            clear.addEventListener('click', () => {
                const before = [...this.selectedIds];
                if (!before.length) return;
                // Undo restores the selection from before the first removal of this run.
                const base = this._selectionUndo || before;
                this.commitSelection([]);
                const n = base.length;
                this.setSelectionNotice(`Cleared ${StrategyUI.countStrategies(n)}`, {
                    undo: base,
                    announce: `Selection cleared: ${StrategyUI.countStrategies(n)} removed.`,
                });
                // Clear is now disabled; keep keyboard focus on the card.
                if (choose) choose.focus({ preventScroll: true });
            });
        }

        const toggle = document.getElementById('selectedShowAll');
        if (toggle) {
            toggle.addEventListener('click', () => {
                const collapsing = this._showAllSelected;
                const before = toggle.getBoundingClientRect().top;
                this._showAllSelected = !this._showAllSelected;
                this.renderSelectedStrategies();
                // "Show fewer" removes the rows above the toggle: scroll by the
                // same amount so the toggle (and focus) stays where it was.
                if (collapsing) {
                    const shift = toggle.getBoundingClientRect().top - before;
                    if (shift) window.scrollBy(0, shift);
                }
            });
        }

        const undo = document.getElementById('selectionUndo');
        if (undo) {
            undo.addEventListener('click', () => {
                const ids = this._selectionUndo;
                if (!ids) return;
                this.commitSelection(ids);
                if (choose) choose.focus({ preventScroll: true });
            });
        }
        const dismiss = document.getElementById('selectionNoticeDismiss');
        if (dismiss) {
            dismiss.addEventListener('click', () => {
                this.setSelectionNotice('');
                if (choose) choose.focus({ preventScroll: true });
            });
        }

        // One delegated handler for the per-row remove buttons.
        const list = document.getElementById('strategySelectedList');
        if (list) {
            list.addEventListener('click', (e) => {
                const btn = e.target.closest('button[data-remove]');
                if (btn) this.removeFromSelection(btn.dataset.remove);
            });
        }
        if (this.picker) this.picker.wire();
    }

    openStrategyPicker() {
        if (this.picker) this.picker.open();
    }

    /** Commit a new selection (ids that are not in the library are ignored). */
    commitSelection(ids) {
        const valid = new Set(this.strategies.map(s => s.id));
        this.selectedIds = new Set([...ids].filter(id => valid.has(id)));
        this.setSelectionNotice('');
        this.renderSelectedStrategies();
        this.updateSelectionCount();
        this.refreshSweepRanges();
    }

    /**
     * The card's x. Removals (and a Clear) made while the Undo notice is up
     * form one run: the notice counts them all ("Removed 3 strategies") and
     * Undo restores the selection from before the first one.
     */
    removeFromSelection(id) {
        if (!this.selectedIds.has(id)) return;
        const list = document.getElementById('strategySelectedList');
        const buttons = list ? [...list.querySelectorAll('button[data-remove]')] : [];
        const index = buttons.findIndex(b => b.dataset.remove === id);
        const base = this._selectionUndo || [...this.selectedIds];
        const removed = this.strategies.find(s => s.id === id);
        this.selectedIds.delete(id);
        this.renderSelectedStrategies();
        this.updateSelectionCount();
        this.refreshSweepRanges();
        const gone = base.filter(x => !this.selectedIds.has(x));
        const names = new Map(this.strategies.map(s => [s.id, s.name]));
        this.setSelectionNotice(`Removed ${StrategyUI.countStrategies(gone.length)}`, {
            undo: base,
            announce: `Removed \u201c${removed ? removed.name : 'a strategy'}\u201d from the selection.`,
            title: `Removed ${StrategyUI.listNames(gone.map(x => names.get(x) || x), 3)}.`,
        });
        // Focus moves to the row that took this one's place, else the one before, else Choose.
        const after = list ? [...list.querySelectorAll('button[data-remove]')] : [];
        const next = after[Math.min(index, after.length - 1)] || document.getElementById('chooseStrategiesBtn');
        if (next) next.focus({ preventScroll: true });
    }

    /** "1 strategy", "3 strategies". */
    static countStrategies(n) {
        return `${n} strateg${n === 1 ? 'y' : 'ies'}`;
    }

    /**
     * Show (or with '' hide) the card's notice: a short line in the header
     * (``text``), the full sentence for screen readers (``announce``, written
     * to the always-rendered #selectionAnnounce live region) and as a tooltip
     * (``title``). ``undo`` is the selection the Undo button restores through
     * commitSelection(); the notice can always be dismissed with its x.
     */
    setSelectionNotice(text, { undo = null, announce = '', title = '' } = {}) {
        const el = document.getElementById('selectionNotice');
        if (!el) return;
        const textEl = document.getElementById('selectionNoticeText') || el;
        textEl.textContent = text || '';
        const full = text ? (announce || text) : '';
        textEl.title = text ? (title || full) : '';
        this._selectionUndo = text && undo ? [...undo] : null;
        const undoBtn = document.getElementById('selectionUndo');
        if (undoBtn) undoBtn.hidden = !this._selectionUndo;
        el.hidden = !text;
        if (text) this.announceSelection(full);
    }

    /** Write ``message`` to the polite live region (a repeat is still announced). */
    announceSelection(message) {
        const live = document.getElementById('selectionAnnounce');
        if (!live) return;
        // The same text twice in a row is not re-announced: vary it invisibly.
        live.textContent = live.textContent === message ? `${message}\u00a0` : message;
    }

    /** "Open Strategy Library": bring the library panel into view and focus New Strategy. */
    goToStrategyLibrary() {
        const panel = document.getElementById('strategyPanel');
        if (!panel) return;
        panel.scrollIntoView({ block: 'start' });
        const target = document.getElementById('addStrategyBtn') || panel;
        target.focus({ preventScroll: true });
    }

    /**
     * "A", "A and B", "A, B and C", "A, B, C and 2 more" (names in curly
     * quotes); ``extra`` counts unnamed items that go into "N more".
     */
    static listNames(names, max = 3, extra = 0) {
        const shown = names.slice(0, max).map(n => `\u201c${n}\u201d`);
        const rest = names.length - shown.length + extra;
        if (rest > 0) return `${shown.join(', ')} and ${rest} more`;
        if (shown.length <= 1) return shown.join('');
        return `${shown.slice(0, -1).join(', ')} and ${shown[shown.length - 1]}`;
    }

    /**
     * After a library reload (create / delete / import): drop selected ids that
     * no longer exist (with a notice naming them), then redraw the card and the
     * sweep ranges.
     */
    renderSelectionList() {
        const valid = new Set(this.strategies.map(s => s.id));
        const dropped = [...this.selectedIds].filter(id => !valid.has(id));
        if (dropped.length) {
            this.selectedIds = new Set([...this.selectedIds].filter(id => valid.has(id)));
            const known = this._selectedNames || new Map();
            const names = dropped.map(id => known.get(id)).filter(Boolean);
            const n = dropped.length;
            const who = names.length
                ? StrategyUI.listNames(names, 3, n - names.length)
                : `${n} selected strateg${n === 1 ? 'y' : 'ies'}`;
            const sentence = `${who} ${n === 1 ? 'is' : 'are'} no longer in the library `
                + `and ${n === 1 ? 'was' : 'were'} removed from the selection.`;
            this.setSelectionNotice(`Removed ${n} deleted strateg${n === 1 ? 'y' : 'ies'}`, { announce: sentence });
        }
        this.renderSelectedStrategies();
        if (this.picker && this.picker.isOpen()) this.picker.refresh();
        this.updateSelectionCount();
        this.refreshSweepRanges();
    }

    /** Display fields of a strategy for the card and the picker (plain strings, never HTML). */
    selectionMeta(strategy) {
        const raw = String(strategy.signal_type ?? '').trim();
        const resolved = this.resolveModelKey(raw);
        const modelKey = resolved || raw.toLowerCase() || 'unknown';
        const modelLabel = resolved ? this.entryModelLabel(resolved) : (raw || 'Unknown entry model');
        const structureKey = String((strategy.parameters || {}).STRUCTURE ?? '').trim();
        const structureLabel = structureKey ? this.structureLabel(structureKey) : 'No structure set';
        const tag = this.strategyTag(strategy);
        const tagName = tag === 'whispertrades' ? 'WhisperTrades' : 'Custom';
        const name = String(strategy.name ?? '') || String(strategy.strategy_id ?? '');
        const strategyId = String(strategy.strategy_id ?? '');
        const unsupported = this.provenanceOf(strategy).unsupported.length;
        const haystack = [name, strategyId, raw, modelKey, modelLabel, structureKey, structureLabel,
            tag, tagName, tag === 'whispertrades' ? 'wt' : ''].join('\n').toLowerCase();
        return { id: strategy.id, name, strategyId, modelKey, modelLabel, structureKey, structureLabel, tag, tagName, unsupported, haystack };
    }

    /** The WhisperTrades / Custom badge for a selection meta (the library's wording), built without innerHTML. */
    tagBadge(meta) {
        const badge = document.createElement('span');
        badge.className = `badge badge-sm ${meta.tag === 'whispertrades' ? 'badge-whispertrades' : 'badge-non-whispertrades'}`;
        badge.textContent = meta.tagName;
        badge.title = meta.tag === 'whispertrades'
            ? StrategyUI.TAG_TITLES.whispertrades : StrategyUI.TAG_TITLES.custom;
        return badge;
    }

    /**
     * Compact "N unsupported" badge for the picker and the selection list
     * (null when the definition has none): the same list as the library's
     * badge, in its tooltip and accessible name.
     */
    unsupportedChip(strategy) {
        const prov = this.provenanceOf(strategy);
        const n = prov.unsupported.length;
        if (!n) return null;
        const chip = document.createElement('span');
        chip.className = 'badge badge-sm badge-warn badge-unsupported-chip';
        chip.textContent = `${n} unsupported`;
        chip.title = StrategyUI.unsupportedTitle(prov.unsupported);
        chip.setAttribute('aria-label', `${n} unsupported source setting${n === 1 ? '' : 's'}: ${prov.unsupported.join('; ')}`);
        return chip;
    }

    /** The committed selection in the picker's sort order (default name A-Z). */
    selectedInPickerOrder() {
        const metas = this.getSelectedStrategies().map(s => this.selectionMeta(s));
        const sort = this.picker ? this.picker.sort : { key: 'name', dir: 'asc' };
        return typeof StrategyPicker !== 'undefined' ? StrategyPicker.sortMetas(metas, sort) : metas;
    }

    renderSelectedStrategies() {
        const list = document.getElementById('strategySelectedList');
        if (!list) return;
        const empty = document.getElementById('selectedEmpty');
        const toggle = document.getElementById('selectedShowAll');
        const metas = this.selectedInPickerOrder();
        // Names of the committed selection, for the notice when a reload drops some.
        this._selectedNames = new Map(metas.map(m => [m.id, m.name]));
        if (metas.length <= StrategyUI.SELECTED_PREVIEW) this._showAllSelected = false;
        const limit = this._showAllSelected ? metas.length : StrategyUI.SELECTED_PREVIEW;

        list.replaceChildren(...metas.slice(0, limit).map(m => this.buildSelectedRow(m)));
        list.hidden = !metas.length;
        if (empty) {
            empty.hidden = metas.length > 0;
            // An empty library gets its own message and a way to the Strategy Library.
            const noLibrary = !this.strategies.length;
            empty.classList.toggle('is-library-empty', noLibrary);
            const text = document.getElementById('selectedEmptyText');
            if (text) {
                text.textContent = noLibrary
                    ? 'Your strategy library is empty. Build or import strategies in the Strategy Library first.'
                    : 'No strategies selected.';
            }
            const library = document.getElementById('openLibraryFromSelection');
            if (library) library.hidden = !noLibrary;
            // One primary call to action: the library button while there is nothing to choose.
            const choose = document.getElementById('chooseStrategiesBtn');
            if (choose) choose.classList.toggle('btn-primary', !noLibrary);
        }
        if (toggle) {
            toggle.hidden = metas.length <= StrategyUI.SELECTED_PREVIEW;
            toggle.textContent = this._showAllSelected ? 'Show fewer' : `Show all ${metas.length}`;
            toggle.setAttribute('aria-expanded', String(this._showAllSelected));
        }
    }

    buildSelectedRow(meta) {
        const li = document.createElement('li');
        li.className = 'selected-strategy';
        li.dataset.id = meta.id;

        const text = document.createElement('div');
        text.className = 'selected-strategy-text';
        const name = document.createElement('span');
        name.className = 'selected-strategy-name';
        name.textContent = meta.name;

        // id · entry model · structure · tag. Each item carries the "·" before
        // it (CSS ::before) and the box clips the one that starts a line, so a
        // wrapped line never ends or starts with a stray separator.
        const details = document.createElement('span');
        details.className = 'selected-strategy-meta';
        const items = document.createElement('span');
        items.className = 'meta-items';
        const code = document.createElement('code');
        if (typeof StrategyPicker !== 'undefined') code.appendChild(StrategyPicker.breakableId(meta.strategyId));
        else code.textContent = meta.strategyId;
        const strategy = this.strategies.find(s => s.id === meta.id);
        const unsupported = strategy ? this.unsupportedChip(strategy) : null;
        const parts = [code, meta.modelLabel, meta.structureLabel, this.tagBadge(meta)].concat(unsupported ? [unsupported] : []);
        parts.forEach((part, i) => {
            const item = document.createElement('span');
            item.className = i === 0 ? 'meta-item meta-item-id' : 'meta-item';
            if (typeof part === 'string') item.textContent = part;
            else item.appendChild(part);
            items.appendChild(item);
        });
        details.appendChild(items);
        text.append(name, details);

        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'selected-strategy-remove';
        remove.dataset.remove = meta.id;
        remove.setAttribute('aria-label', `Remove ${meta.name}`);
        remove.title = 'Remove from the selection';
        remove.textContent = '\u00d7';

        li.append(text, remove);
        return li;
    }

    updateSelectionCount() {
        const n = this.selectedIds.size;
        const el = document.getElementById('selectionCount');
        if (el) {
            el.textContent = `${n} selected`;
            el.classList.toggle('is-empty', n === 0);   // neutral, not amber, at 0
        }
        const choose = document.getElementById('chooseStrategiesBtn');
        if (choose) choose.textContent = n ? `Edit selection (${n})` : 'Choose strategies\u2026';
        const clear = document.getElementById('clearStrategySelection');
        if (clear) clear.disabled = n === 0;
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
            if (this.strategyTag(s) === 'whispertrades') wt += 1;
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
     * maps to a setting a WhisperTrades bot can express - in that case the entry
     * model must also be one the platform supports (fixed time entry). Anything
     * that relies on this backtester's own signal engine is Custom, and a strategy
     * is never both.
     */
    getStrategyBadges(strategy) {
        if (this.strategyTag(strategy) === 'whispertrades') {
            return `<span class="badge badge-whispertrades" title="${this.escape(StrategyUI.TAG_TITLES.whispertrades)}">WhisperTrades</span>`;
        }
        return `<span class="badge badge-non-whispertrades" title="${this.escape(StrategyUI.TAG_TITLES.custom)}">Custom</span>`;
    }

    /** What the WhisperTrades / Custom tag means (it is about parameters, not the source). */
    static TAG_TITLES = {
        whispertrades: 'Every parameter maps to a WhisperTrades bot setting.',
        custom: 'Uses parameters, an entry model or an exit method beyond the WhisperTrades set '
            + '(computed by this backtester), whatever its source document.',
    };

    /** 'whispertrades' | 'custom' (see getStrategyBadges). */
    strategyTag(strategy) {
        const params = strategy.parameters || {};
        const defs = this.catalogDefinitions();

        let hasCustomOnly = false;
        Object.keys(params).forEach(name => {
            // STRUCTURE describes which option structure every backtest runs and
            // is simply not part of the WhisperTrades-surface classification.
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
        // Exit methods this backtester adds (trailing from entry, graduated schedules).
        if (StrategyUI.CUSTOM_EXIT_METHODS.includes(this.strategyExitMethod(params))) {
            hasCustomOnly = true;
        }

        return hasCustomOnly ? 'custom' : 'whispertrades';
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

    /** Saved signal_type spellings the generator treats as another model. */
    static SIGNAL_ALIASES = {
        time_entry: 'time',
        orb_vix_pcs: 'orb',
        vix_pcs: 'iv',
        custom: 'time',
        '': 'time',
    };

    entryModels() {
        return (this.signalCatalog && this.signalCatalog.entry_models) || [];
    }

    entryModel(key) {
        return this.entryModels().find(m => m.key === key) || null;
    }

    entryModelLabel(key) {
        const m = this.entryModel(key);
        return m ? m.label : String(key);
    }

    /** Map a saved signal_type onto a selectable model key (null when unknown). */
    resolveModelKey(signalType) {
        const raw = String(signalType ?? '').trim();
        if (this.entryModel(raw)) return raw;
        const lower = raw.toLowerCase();
        if (this.entryModel(lower)) return lower;
        const alias = StrategyUI.SIGNAL_ALIASES[lower];
        if (alias !== undefined && this.entryModel(alias)) return alias;
        return null;
    }

    populateSignalTypeSelect() {
        const sel = document.getElementById('sbSignalType');
        if (!sel) return;
        sel.innerHTML = '';
        const models = this.entryModels();
        if (!models.length) {
            // Without /api/signals the builder cannot know any model's defaults,
            // so only the plain fixed-time model is offered.
            sel.innerHTML = '<option value="time">Fixed time entry</option>';
            return;
        }
        models.forEach(m => {
            const opt = document.createElement('option');
            opt.value = m.key;
            opt.textContent = m.label;
            const about = this.modelDescription(m);
            opt.title = about;
            // /api/signals lists models the platform cannot run (gex, beta:
            // available=false) so saved rows stay readable; a new strategy can
            // never pick one (the backend rejects it).
            if (m.available === false) {
                opt.disabled = true;
                opt.dataset.unavailable = '1';
                if (!/not available/i.test(opt.textContent)) opt.textContent = `${m.label} (not available on 0dtespx)`;
                // The description already starts "Not available on the 0dtespx platform: ..." for these.
                opt.title = /^not (available|selectable)\b/i.test(about) ? about
                    : `Not selectable: ${about || 'the 0dtespx platform cannot run this entry model.'}`;
            }
            sel.appendChild(opt);
        });
        const usable = models.find(m => m.available !== false);
        if (usable) sel.value = usable.key;
    }

    /**
     * The hint under the entry-model select: 0DTE only, why the unavailable
     * models are greyed out, and what a gate-defined model (needs_gate) needs.
     */
    updateSignalHint() {
        const hint = document.getElementById('sbSignalTypeHint');
        if (!hint || this._builderMode === 'edit') return;
        const sel = document.getElementById('sbSignalType');
        const model = sel ? this.entryModel(sel.value) : null;
        const parts = ['Every strategy is 0DTE SPX only.'];
        const off = this.entryModels().filter(m => m.available === false).map(m => StrategyUI.plainModelLabel(m));
        if (off.length) {
            parts.push(`Greyed out (${off.join(', ')}): not available on the 0dtespx platform, which has no `
                + 'gamma, open-interest or portfolio data.');
        }
        if (model && model.needs_gate) {
            const gates = (model.gate_params || []).map(n => this.paramLabel(n));
            parts.push(`${model.label} needs an active gate${gates.length ? ` (${gates.join(', ')})` : ''}: `
                + 'with every gate off the backend refuses it.');
        }
        hint.textContent = parts.join(' ');
    }

    /** A model's label without its "(not available on 0dtespx)" note: "GEX regime". */
    static plainModelLabel(model) {
        return String((model && (model.label || model.key)) || '').replace(/\s*\(not available[^)]*\)\s*$/i, '').trim();
    }

    /**
     * An entry model's /api/signals description in the builder's words:
     * settings by their catalog labels (ORB_FIRST_BAR -> its label, the
     * "LOWER_/UPPER_X" shorthand as both labels), structure codes by name and
     * any remaining internal token in plain words.
     */
    modelDescription(model) {
        let text = String((model && model.description) || '').trim();
        if (!text) return '';
        const defs = this.catalogDefinitions();
        // "LOWER_/UPPER_CANDLE_CLOSE" and "MAX_LOWER/UPPER_TRIGGERS": both settings.
        text = text.replace(/\b(LOWER|UPPER)_\/(LOWER|UPPER)_([A-Z0-9_]+)\b/g, '$1_$3 / $2_$3');
        text = text.replace(/\b([A-Z0-9]+)_(LOWER|UPPER)\/(LOWER|UPPER)_([A-Z0-9_]+)\b/g, '$1_$2_$4 / $1_$3_$4');
        text = StrategyUI.userWarning(text);
        // Tokens that are no catalog setting ("PLATFORM_ENTRY_WINDOW", "its FIRST_BAR") in words.
        text = text.replace(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g, tok => (defs[tok] ? this.messageLabel(tok)
            : StrategyUI.humanizeEnum(tok).toLowerCase().replace(/\b(orb|ema|sma|rsi|vix|spx|fomc|cpi|nfp|gex)\b/g, w => w.toUpperCase())));
        return text.replace(/\bThe platform entry window is the signal\b/, 'The entry window is the signal')
            // A label ending in its unit next to the same unit ("VIX Move From Open % %", "Minutes minutes").
            .replace(/%\s+%/g, '%').replace(/\b(Minutes)\s+minutes\b/g, '$1');
    }

    /** Select the saved signal_type, adding a marked option if it is not a known model. */
    setSignalSelect(rawSignalType, modelKey) {
        const sel = document.getElementById('sbSignalType');
        sel.querySelectorAll('option[data-extra]').forEach(o => o.remove());
        if (modelKey) {
            sel.value = modelKey;
            return;
        }
        const opt = document.createElement('option');
        opt.value = String(rawSignalType ?? '');
        opt.textContent = `${rawSignalType} (unknown entry model)`;
        opt.dataset.extra = '1';
        sel.appendChild(opt);
        sel.value = opt.value;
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

    static STRUCTURE_LABELS = {
        pcs: 'Put credit spread',
        ccs: 'Call credit spread',
        ic: 'Iron condor',
        short_straddle: 'Short straddle (winged)',
        short_strangle: 'Short strangle',
        long_straddle: 'Long straddle',
        long_strangle: 'Long strangle',
        put_debit_spread: 'Put debit spread',
        call_debit_spread: 'Call debit spread',
        short_butterfly: 'Short butterfly (iron fly)',
        naked_put: 'Naked put',
    };

    /**
     * Display label of a structure. /api/signals is the source: its ``name``
     * (the generator's human label, e.g. "Short straddle (winged = iron
     * butterfly)"), else its ``label`` when that is more than the code
     * title-cased (older backends sent "Pcs"). STRUCTURE_LABELS is only the
     * fallback for a backend without readable labels.
     */
    structureLabel(value) {
        const code = String(value ?? '');
        const listed = ((this.signalCatalog && this.signalCatalog.structures) || [])
            .find(s => s && s.value === value);
        if (listed) {
            const squash = (t) => String(t || '').toLowerCase().replace(/[^a-z0-9]/g, '');
            if (typeof listed.name === 'string' && listed.name.trim()) return listed.name.trim();
            if (typeof listed.label === 'string' && listed.label.trim() && squash(listed.label) !== squash(code)) {
                return listed.label.trim();
            }
        }
        return StrategyUI.STRUCTURE_LABELS[code] || code;
    }

    /**
     * Structures an entry model may use: /api/signals model_structures for the
     * model, restricted to the catalog's STRUCTURE options (what the generator
     * can build) so the dropdown never offers a value the backend rejects.
     */
    allowedStructures(modelKey) {
        const sc = this.signalCatalog || {};
        const def = this.catalogDefinitions().STRUCTURE;
        const buildable = def && Array.isArray(def.options) && def.options.length ? def.options.map(String) : null;

        let list = null;
        const map = sc.model_structures;
        if (map && modelKey && Array.isArray(map[modelKey])) {
            list = map[modelKey].map(String);
        } else if (Array.isArray(sc.structures) && sc.structures.length) {
            list = sc.structures.map(s => String(s.value));
        }
        if (!list) list = buildable ? buildable.slice() : Object.keys(StrategyUI.STRUCTURE_LABELS);
        if (buildable) list = list.filter(v => buildable.includes(v));
        return [...new Set(list)];
    }

    /** Fill the structure dropdown for a model; a saved off-list value stays visible and selected. */
    populateStructureSelect(modelKey, current) {
        const sel = document.getElementById('sbStructure');
        if (!sel) return;
        const allowed = this.allowedStructures(modelKey);
        sel.innerHTML = '';
        const placeholder = document.createElement('option');
        placeholder.value = '';
        placeholder.textContent = allowed.length
            ? '\u2014 Choose a structure \u2014'
            : 'No structure is available for this entry model';
        sel.appendChild(placeholder);
        allowed.forEach(v => {
            const opt = document.createElement('option');
            opt.value = v;
            opt.textContent = this.structureLabel(v);
            sel.appendChild(opt);
        });
        const cur = current == null ? '' : String(current);
        if (cur && !allowed.includes(cur)) {
            const opt = document.createElement('option');
            opt.value = cur;
            opt.textContent = `${this.structureLabel(cur)} (saved value; not offered for this entry model)`;
            opt.dataset.unlisted = '1';
            sel.appendChild(opt);
        }
        sel.value = cur;
    }

    /** Display chip + help per catalog unit (CONTRACT.md "Units are declared"). */
    static UNIT_INFO = {
        percent: { chip: '%', help: 'percent: 50 means 50 %, 0.25 means 0.25 %' },
        delta: { chip: '\u0394 0\u20131', help: 'delta as a fraction 0-1: 0.10 = 10-delta' },
        points: { chip: 'pts', help: 'SPX index points' },
        usd: { chip: '$', help: 'US dollars (option premium per share, e.g. 0.40 = $0.40)' },
        minutes: { chip: 'min', help: 'minutes' },
        time: { chip: 'HH:MM', help: 'clock time, US Eastern (HH:MM)' },
        count: { chip: '#', help: 'count' },
    };

    /**
     * Unit chip for a catalog unit (``unit`` defaults to the definition's
     * own); ``note`` is added to its tooltip (e.g. the method it follows).
     */
    unitChip(def, unit = def ? def.unit : null, note = '', name = null) {
        const info = unit ? StrategyUI.UNIT_INFO[unit] : null;
        if (!info) return null;
        const chip = document.createElement('span');
        chip.className = 'unit-chip';
        chip.dataset.unit = unit;
        chip.textContent = info.chip;
        chip.title = `Unit: ${StrategyUI.unitHelp(name, unit) || info.help}${note ? ` (${note})` : ''}`;
        return chip;
    }

    /**
     * Points of another index than SPX (the catalog's ``points`` covers VIX
     * and RSI levels too, each in its own index's points): the chip's help
     * names which; null for the plain UNIT_INFO help.
     */
    static unitHelp(name, unit) {
        if (unit !== 'points' || !name) return null;
        if (/(^|_)RSI_LEVEL$/.test(name)) return 'RSI points on its 0-100 scale (not SPX points)';
        if (/^VIX_/.test(name)) return 'VIX index points (the VIX level, not SPX points)';
        return null;
    }

    /** Wording of a wing value per method (the label says what the number is). */
    static WING_METHOD_WORDS = { WIDTH: 'width in points', PREMIUM: 'target premium', DELTA: 'target delta' };

    /**
     * The method a method-dependent value follows, upper-cased: the value set
     * in ``values``, else the method parameter's catalog default (what the
     * generator uses when it is absent).
     */
    unitMethodOf(def, values) {
        const methodParam = def && def.unit_method_param;
        if (!methodParam) return null;
        let v = values ? values[methodParam] : undefined;
        if (v === undefined || v === null || String(v).trim() === '') {
            const mdef = this.catalogDefinitions()[methodParam];
            v = mdef ? mdef.default : null;
        }
        return v === undefined || v === null || String(v).trim() === '' ? null : String(v).trim().toUpperCase();
    }

    /**
     * Unit of a parameter for a set of values. Wing values (LONG_*_VALUE,
     * STRANGLE_LONG_VALUE) follow their method: the catalog's
     * ``units_by_method`` (WIDTH points, PREMIUM dollars, DELTA a fraction).
     */
    unitFor(def, values) {
        if (!def) return null;
        const byMethod = def.units_by_method;
        if (def.unit_method_param && byMethod && typeof byMethod === 'object') {
            const method = this.unitMethodOf(def, values);
            if (method && byMethod[method]) return byMethod[method];
        }
        return def.unit || null;
    }

    /** Builder label of a parameter; a wing value names what its method makes it. */
    valueLabel(name, def, values) {
        const base = this.paramLabel(name);
        if (!def || !def.unit_method_param || !def.units_by_method) return base;
        const word = StrategyUI.WING_METHOD_WORDS[this.unitMethodOf(def, values)];
        return word ? `${base} (${word})` : base;
    }

    /** Builder unit chip of a parameter (method-aware). */
    builderUnitChip(name, def, values) {
        const unit = this.unitFor(def, values);
        const method = def && def.unit_method_param ? this.unitMethodOf(def, values) : null;
        const note = method ? `${this.paramLabel(def.unit_method_param)} = ${method}` : '';
        return this.unitChip(def, unit, note, name);
    }

    /** Re-draw the heads of the builder rows whose unit follows ``methodParam``. */
    refreshDependentUnits(methodParam) {
        const defs = this.catalogDefinitions();
        Object.keys(defs).filter(n => defs[n] && defs[n].unit_method_param === methodParam).forEach((n) => {
            const row = document.querySelector(`#paramEditor .param-row[data-param="${CSS.escape(n)}"]`);
            const head = row && row.querySelector('.param-head');
            if (!head) return;
            const fresh = this.buildParamHead(n, defs[n]);
            const oldLabel = head.querySelector('.param-label');
            const newLabel = fresh.querySelector('.param-label');
            if (oldLabel && newLabel && oldLabel.htmlFor) newLabel.htmlFor = oldLabel.htmlFor;
            head.replaceWith(fresh);
        });
    }

    /**
     * Sweep-row unit chip: the unit every selected strategy defining the
     * parameter uses, or "unit depends on method" when their methods differ
     * or the method itself is swept.
     */
    sweepUnitChip(name, def) {
        if (!def || !def.unit_method_param || !def.units_by_method) return this.unitChip(def, def ? def.unit : null, '', name);
        const methodParam = def.unit_method_param;
        const panel = document.getElementById('sweepRanges');
        const sweptRow = panel && panel.querySelector(`.sweep-range-row[data-param="${CSS.escape(methodParam)}"] .sweep-include`);
        const units = new Map();
        this.getSelectedStrategies().forEach((strategy) => {
            const params = strategy.parameters || {};
            if (!Object.prototype.hasOwnProperty.call(params, name)) return;
            const unit = this.unitFor(def, params);
            const method = this.unitMethodOf(def, params);
            if (!units.has(unit)) units.set(unit, new Set());
            units.get(unit).add(method);
        });
        if ((sweptRow && sweptRow.checked) || units.size > 1) {
            const chip = document.createElement('span');
            chip.className = 'unit-chip unit-chip-mixed';
            chip.dataset.unit = 'by-method';
            chip.textContent = 'unit depends on method';
            const why = sweptRow && sweptRow.checked
                ? `${this.paramLabel(methodParam)} is swept too`
                : `the selected strategies use different ${this.paramLabel(methodParam)} values`;
            chip.title = `${why}: WIDTH = points, PREMIUM = dollars, DELTA = a delta fraction.`;
            return chip;
        }
        const [unit, methods] = units.size ? [...units.entries()][0] : [def.unit, new Set([this.unitMethodOf(def, {})])];
        const method = [...methods][0];
        return this.unitChip(def, unit, method ? `${this.paramLabel(methodParam)} = ${method}` : '', name);
    }

    /** Keep the method-dependent sweep chips in step with the method rows and the selection. */
    refreshSweepUnitChips() {
        const panel = document.getElementById('sweepRanges');
        if (!panel) return;
        const defs = this.catalogDefinitions();
        panel.querySelectorAll('.sweep-range-row').forEach((row) => {
            const def = defs[row.dataset.param];
            if (!def || !def.unit_method_param) return;
            const cell = row.querySelector('.sweep-range-name');
            const old = cell && cell.querySelector('.unit-chip');
            const fresh = this.sweepUnitChip(row.dataset.param, def);
            if (!cell) return;
            if (old && fresh && old.textContent === fresh.textContent && old.title === fresh.title) return;
            if (old) old.remove();
            if (fresh) cell.querySelector('.sweep-range-label').after(fresh);
        });
    }

    /**
     * Catalog-internal parameters exempt from the "add parameter" menu.
     * USE_TRAILING_STOP is the legacy WhisperTrades toggle and
     * TRAILING_STOP_ENABLED the custom trailing-stop flag; both are superseded
     * by EXIT_METHOD. ENTRY_MIN_EPOCH is no longer needed by any exit method.
     * Saved values of these are still shown and preserved.
     */
    static EXIT_METHOD_INTERNAL = ['ENTRY_MIN_EPOCH', 'USE_TRAILING_STOP', 'TRAILING_STOP_ENABLED'];

    /** Exit methods WhisperTrades has no setting for (shown as Custom). */
    static CUSTOM_EXIT_METHODS = ['trailing_stop', 'graduated_tp', 'graduated_sl'];

    /**
     * Parameters each EXIT_METHOD needs to actually fire. Choosing an exit
     * method adds exactly these. Graduated methods measure minutes from the
     * recorded entry fill, so they need no ENTRY_MIN_EPOCH (CONTRACT.md 4).
     */
    static EXIT_METHOD_REQUIRES = {
        standard: [],
        trailing_profit: ['ARM_PCT', 'TRAIL_PCT'],
        trailing_stop: ['TRAIL_PCT'],
        graduated_tp: ['GRADUATED_TP'],
        graduated_sl: ['GRADUATED_SL'],
    };

    /** Parameters a NEW strategy starts with, regardless of legs (visible, removable). */
    static BASE_REQUIRED = [
        'DAYS_OF_WEEK', 'ENTRY_TIME_START', 'ENTRY_TIME_END', 'FREQUENCY',
        'PROFIT_TARGET_PCT', 'STOP_LOSS_PCT', 'POSITION_SIZE',
    ];

    /**
     * The leg parameters of each option structure, and nothing else:
     * - strikes: the SHORT_<SIDE>_DELTA of each delta-selected side;
     * - wings: per wing side, the parameters that size that wing.
     * Exit / risk parameters (SHORT_DELTA_STOP, stops, targets...) and the
     * optional MAX_SPREAD_WIDTH cap are never part of a structure: they apply
     * only when the definition sets them (CONTRACT.md 3).
     */
    static STRUCTURE_LEGS = {
        pcs: { strikes: ['SHORT_PUT_DELTA'], wings: { put: ['LONG_PUT_METHOD', 'LONG_PUT_VALUE'] } },
        ccs: { strikes: ['SHORT_CALL_DELTA'], wings: { call: ['LONG_CALL_METHOD', 'LONG_CALL_VALUE'] } },
        ic: {
            strikes: ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'],
            wings: { put: ['LONG_PUT_METHOD', 'LONG_PUT_VALUE'], call: ['LONG_CALL_METHOD', 'LONG_CALL_VALUE'] },
        },
        short_strangle: {
            strikes: ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'],
            wings: { both: ['STRANGLE_LONG_METHOD', 'STRANGLE_LONG_VALUE'] },
        },
        short_straddle: { strikes: [], wings: { both: ['WING_WIDTH'] } },
        short_butterfly: { strikes: [], wings: { both: ['WING_WIDTH'] } },
        long_straddle: { strikes: [], wings: {} },
        long_strangle: { strikes: ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'], wings: {} },
        put_debit_spread: { strikes: ['SHORT_PUT_DELTA'], wings: { put: ['LONG_PUT_METHOD', 'LONG_PUT_VALUE'] } },
        call_debit_spread: { strikes: ['SHORT_CALL_DELTA'], wings: { call: ['LONG_CALL_METHOD', 'LONG_CALL_VALUE'] } },
    };

    /** Structure-wide parameters that size wings (a saved one is never overridden). */
    static SHARED_WING_PARAMS = ['SPREAD_WIDTH', 'SPREAD_WIDTH_PCT', 'WING_WIDTH',
        'STRANGLE_LONG_METHOD', 'STRANGLE_LONG_VALUE'];

    /** Every leg parameter of a structure (strikes and wings). */
    static structureLegParams(structure) {
        const legs = StrategyUI.STRUCTURE_LEGS[structure];
        if (!legs) return [];
        return [...new Set(legs.strikes.concat(...Object.values(legs.wings)))];
    }

    /**
     * Whether a wing side already has a size in `values`: its own per-leg
     * LONG_<SIDE>_METHOD / VALUE, or any structure-wide width. The generator
     * gives a per-leg LONG_<SIDE>_VALUE precedence over SPREAD_WIDTH,
     * SPREAD_WIDTH_PCT and WING_WIDTH, so adding one over a saved width would
     * silently change the wing.
     */
    static wingIsSized(values, side) {
        const set = name => values[name] !== undefined && values[name] !== null && values[name] !== '';
        const sides = side === 'both' ? ['PUT', 'CALL'] : [side.toUpperCase()];
        return StrategyUI.SHARED_WING_PARAMS.some(set)
            || sides.some(s => set(`LONG_${s}_METHOD`) || set(`LONG_${s}_VALUE`));
    }

    /**
     * Leg parameters a structure still lacks in `values`: each missing strike
     * delta, and the wing parameters of every wing side nothing sizes yet.
     * Added at their catalog defaults, which is what the generator falls back
     * to when they are absent, so adding them shows the legs without changing
     * them. A side whose strike a rule places (Short Strikes at Expected
     * Move %, Short <Side> OTM %) gets no delta: both would be refused.
     */
    missingLegParams(structure, values) {
        const legs = StrategyUI.STRUCTURE_LEGS[structure];
        if (!legs) return [];
        const out = legs.strikes.filter(name => values[name] === undefined
            && this.strikeRuleOf(values, structure, name === 'SHORT_PUT_DELTA' ? 'PUT' : 'CALL') === 'delta');
        Object.entries(legs.wings).forEach(([side, names]) => {
            if (StrategyUI.wingIsSized(values, side)) return;
            names.forEach((name) => { if (values[name] === undefined && !out.includes(name)) out.push(name); });
        });
        return out;
    }

    /** Reading order inside a section: earliest before latest, arm before trail... */
    static READING_ORDER = [
        'DAYS_OF_WEEK', 'ENTRY_TIME_START', 'ENTRY_TIME_END', 'FREQUENCY',
        'SHORT_EM_PCT', 'SHORT_EM_RULE',
        'SHORT_PUT_OTM_PCT', 'SHORT_PUT_DELTA', 'SHORT_PUT_DELTA_MIN', 'SHORT_PUT_DELTA_MAX', 'LONG_PUT_METHOD', 'LONG_PUT_VALUE',
        'SHORT_CALL_OTM_PCT', 'SHORT_CALL_DELTA', 'SHORT_CALL_DELTA_MIN', 'SHORT_CALL_DELTA_MAX', 'LONG_CALL_METHOD', 'LONG_CALL_VALUE',
        'STRANGLE_LONG_METHOD', 'STRANGLE_LONG_VALUE', 'WING_WIDTH', 'SPREAD_WIDTH', 'MAX_SPREAD_WIDTH',
        'EXIT_METHOD', 'PROFIT_TARGET_PCT', 'STOP_LOSS_PCT', 'SHORT_DELTA_STOP',
        'ARM_PCT', 'TRAIL_PCT', 'GRADUATED_TP', 'GRADUATED_SL',
        'POSITION_SIZE',
    ];

    static readingRank(name) {
        const i = StrategyUI.READING_ORDER.indexOf(name);
        return i < 0 ? Infinity : i;
    }

    /**
     * Sort key of a parameter name for the rest of a section: alphabetical,
     * but the two ends of a pair in reading order, Min before Max, Before
     * before After, Earliest before Latest, Start before End
     * (PREMIUM_MIN / PREMIUM_MAX, FOMC_DAYS_BEFORE / _AFTER, VIX_MIN / VIX_MAX).
     */
    static pairKey(name) {
        const rank = { MIN: '0', MAX: '1', BEFORE: '0', AFTER: '1', START: '0', END: '1', EARLIEST: '0', LATEST: '1' };
        let key = String(name);
        // The daily RSI filter reads Period, Relationship, Level (its catalog order).
        const rsi = /^DAILY_RSI_(PERIOD|MODE|LEVEL)$/.exec(key);
        if (rsi) return `DAILY_RSI_\u0001${{ PERIOD: 0, MODE: 1, LEVEL: 2 }[rsi[1]]}`;
        // A leading Earliest / Latest sorts with the rest of the name ("STOP_TIME").
        const lead = /^(EARLIEST|LATEST)_(.+)$/.exec(key);
        if (lead) key = `${lead[2]}_${lead[1]}`;
        return key.split('_').map(w => (rank[w] !== undefined ? `\u0001${rank[w]}` : w)).join('_');
    }

    /** Section order of two parameter names: the reading order first, then pairKey. */
    static compareParams(a, b) {
        const oa = StrategyUI.readingRank(a);
        const ob = StrategyUI.readingRank(b);
        if (oa !== ob) return oa < ob ? -1 : 1;
        const ka = StrategyUI.pairKey(a);
        const kb = StrategyUI.pairKey(b);
        return ka < kb ? -1 : (ka > kb ? 1 : 0);
    }

    /** Case-insensitive match of a value against a select's options (null when none). */
    static matchOption(options, value) {
        if (value === undefined || value === null || !Array.isArray(options)) return null;
        const exact = options.find(o => o === value || String(o) === String(value));
        if (exact !== undefined) return exact;
        const lower = String(value).toLowerCase();
        const hit = options.find(o => String(o).toLowerCase() === lower);
        return hit === undefined ? null : hit;
    }

    /** Bring a seeded enum value onto the catalog's spelling (e.g. "BOTH" -> "both"). */
    canonicalEnum(name, value) {
        const def = this.catalogDefinitions()[name];
        if (!def || !Array.isArray(def.options) || !def.options.length) return value;
        if (def.param_type !== 'select') return value;
        const hit = StrategyUI.matchOption(def.options, value);
        return hit === null ? value : hit;
    }

    /** Catalog default for a parameter (cloned, enum spelling canonical). */
    defaultValueFor(name) {
        const def = this.catalogDefinitions()[name] || {};
        // An empty graduated schedule ("[]") is no schedule: start blank so the
        // example placeholder ("(30,50),(60,25)", graduatedPlaceholder) shows
        // and nothing inert is saved.
        if (def.param_type === 'graduated') {
            const d = def.default;
            const empty = d === undefined || d === null || (Array.isArray(d) && !d.length)
                || (typeof d === 'string' && /^\s*(\[\s*\])?\s*$/.test(d));
            if (empty) return null;
        }
        // A number or time without a catalog default is "off" when empty, and
        // 0 can be a real value (Min % From Open 0 = at or above the open), so
        // it starts empty instead of at 0.
        if ((def.default === undefined || def.default === null)
            && ['number', 'string'].includes(def.param_type || 'number')) {
            return null;
        }
        const value = (def.default !== undefined && def.default !== null)
            ? def.default
            : this.emptyValueFor(def);
        return this.canonicalEnum(name, StrategyUI.clone(value));
    }

    /** The "no structure saved" warning of a saved row (cleared once one is chosen). */
    noteMissingStructure() {
        this.addNotice('warn', 'This strategy has no option structure saved. Choose one before '
            + 'saving or validating; the backend no longer assumes a put credit spread.', 'structure-missing');
    }

    /**
     * Apply an option structure chosen by the user: add only the leg
     * parameters it still lacks (see missingLegParams; never an exit or risk
     * parameter, never over a saved value or wing width) and drop the legs of
     * the previous structure it does not use. On a saved strategy every
     * parameter added or removed is listed in a notice.
     */
    applyStructure(structure, previous) {
        const defs = this.catalogDefinitions();
        const values = this._builderValues || (this._builderValues = {});
        if (!structure) {
            if (values.STRUCTURE) this._lastStructure = values.STRUCTURE;
            delete values.STRUCTURE;
            this.removeNotice('structure');
            if (this._builderMode === 'edit') this.noteMissingStructure();
            this.renderBuilderTabs();
            return;
        }
        const prev = previous || this._lastStructure || null;
        const changed = !!prev && prev !== structure;
        const needed = new Set(StrategyUI.structureLegParams(structure));
        const removed = [];
        if (changed) {
            StrategyUI.structureLegParams(prev).forEach((name) => {
                if (!needed.has(name) && name in values) {
                    delete values[name];
                    removed.push(name);
                }
            });
            // Strike bounds of a side the new structure does not sell by
            // delta, and a centre delta outside the fly family, do nothing.
            const sold = this.deltaSoldSides(structure);
            ['PUT', 'CALL'].forEach((side) => {
                if (sold.includes(side)) return;
                [`SHORT_${side}_DELTA_MIN`, `SHORT_${side}_DELTA_MAX`].forEach((name) => {
                    if (name in values) {
                        delete values[name];
                        removed.push(name);
                    }
                });
            });
            if (!this.isFlyStructure(structure)) {
                ['CENTER_CALL_DELTA', 'CENTER_PUT_DELTA'].forEach((name) => {
                    if (name in values) {
                        delete values[name];
                        removed.push(name);
                    }
                });
            }
            // A strike rule places only a short strike a credit structure
            // sells (an OTM % one side's): on a side the new structure does not
            // sell, or a structure that sells none, it is refused or inert.
            Object.entries(StrategyUI.OTM_PARAMS).forEach(([side, name]) => {
                if (!sold.includes(side) && name in values) {
                    delete values[name];
                    removed.push(name);
                }
            });
            if (!sold.length) {
                [StrategyUI.EM_PARAM, ...StrategyUI.EM_COMPANIONS].forEach((name) => {
                    if (name in values) {
                        delete values[name];
                        removed.push(name);
                    }
                });
            }
        }
        values.STRUCTURE = structure;
        this._lastStructure = null;
        // Legs the saved strategy had (removed by an earlier structure change
        // in this session) come back with their saved values first; never a
        // delta of a side a strike rule places.
        const saved = this._builderMode === 'edit' && this._editingStrategy
            ? (this._editingStrategy.parameters || {}) : {};
        const restored = [];
        needed.forEach((name) => {
            const side = /^SHORT_(PUT|CALL)_DELTA$/.exec(name);
            if (side && this.strikeRuleOf(values, structure, side[1]) !== 'delta') return;
            if (values[name] === undefined && Object.prototype.hasOwnProperty.call(saved, name)) {
                values[name] = StrategyUI.clone(saved[name]);
                restored.push(name);
            }
        });
        const added = [];
        this.missingLegParams(structure, values).forEach((name) => {
            if (!defs[name]) return;
            values[name] = this.defaultValueFor(name);
            added.push(name);
        });

        this.removeNotice('structure-missing');
        if (this.allowedStructures(this._currentModel).includes(structure)) this.removeNotice('structure-invalid');
        if (changed || this._builderMode === 'edit') {
            // Settings by their catalog labels and values in words, as the rows show them.
            const named = n => this.messageLabel(n);
            const pair = n => `${named(n)} = ${this.paramDisplay(n, values[n], values).text}`;
            const label = this.structureLabel(structure);
            this.addNotice('info', (changed ? `Structure changed to ${label}.` : `Structure set to ${label}.`)
                + (removed.length ? ` Removed ${removed.map(named).join(', ')} (legs of ${this.structureLabel(prev)}).` : '')
                + (restored.length
                    ? ` Restored the saved ${restored.map(pair).join(', ')}.` : '')
                + (added.length
                    ? ` Added its missing legs with catalog defaults: ${added.map(pair).join(', ')}.`
                    : (restored.length ? '' : ' No parameter was added: its legs use the saved values.'))
                + ' No exit or risk parameter was added.', 'structure');
        }
        this.renderBuilderTabs();
    }

    /** Apply an exit method chosen by the user: swap in its parameters, drop superseded ones. */
    applyExitMethod(method) {
        const values = this._builderValues || (this._builderValues = {});
        const requires = StrategyUI.EXIT_METHOD_REQUIRES[method] || [];

        // The last Save / Validate answer and a Save attempt's "needs a schedule"
        // problems are out of date once the method changes.
        ['EXIT_METHOD', ...Object.values(StrategyUI.EXIT_METHOD_REQUIRES).flat()].forEach(n => this.clearServerChecks(n));

        // An explicit method supersedes the legacy toggle.
        delete values.USE_TRAILING_STOP;
        Object.keys(StrategyUI.EXIT_METHOD_REQUIRES).forEach((key) => {
            (StrategyUI.EXIT_METHOD_REQUIRES[key] || []).forEach((name) => {
                if (!requires.includes(name)) delete values[name];
            });
        });

        values.EXIT_METHOD = method;
        requires.forEach((name) => {
            if (values[name] === undefined) values[name] = this.defaultValueFor(name);
        });

        // Profit Target % is active the whole time under graduated take profit, so a
        // seeded one would close every position before any step above it: a new
        // strategy's untouched target is set aside (said in a notice) and returns
        // when another method is chosen.
        const pt = 'PROFIT_TARGET_PCT';
        if (method === 'graduated_tp') {
            const seeded = values[pt];
            if (this._builderMode === 'new' && seeded !== undefined && seeded !== null && seeded !== ''
                && !(this._touchedParams && this._touchedParams.has(pt))) {
                this._setAsideTarget = seeded;
                delete values[pt];
                const L = n => this.messageLabel(n);
                this.addNotice('info', `${L(pt)} ${seeded} (the starting default) was removed: with ${L('EXIT_METHOD')} `
                    + `"${StrategyUI.exitMethodShortLabel(method)}" it is active the whole time, so it would close the `
                    + `position before any step of ${seeded}% or more could. Add it back to keep a target after the `
                    + 'last step; choosing another exit method brings it back.', 'exit-target');
            }
        } else if (this._setAsideTarget !== undefined) {
            if (values[pt] === undefined) values[pt] = this._setAsideTarget;
            this._setAsideTarget = undefined;
            this.removeNotice('exit-target');
        }

        this.renderBuilderTabs();
    }

    /**
     * Record a parameter the user edited, added or removed in this builder
     * (an untouched seeded value may be set aside by applyExitMethod; a quiet
     * check of the field shows from now on).
     */
    touchParam(name) {
        (this._touchedParams || (this._touchedParams = new Set())).add(name);
        if (name === 'PROFIT_TARGET_PCT' && this._setAsideTarget !== undefined) {
            this._setAsideTarget = undefined;
            this.removeNotice('exit-target');
        }
    }

    paramLabel(name) {
        const def = this.catalogDefinitions()[name];
        return def && def.label ? def.label : name;
    }

    /** "SKIP_SESSION" / "trailing_profit" -> "Skip session" / "Trailing profit". */
    static humanizeEnum(value) {
        const text = String(value ?? '').trim();
        if (!/^[A-Za-z][A-Za-z0-9]*([_-][A-Za-z0-9]+)*$/.test(text)) return text;
        if (!/[_-]/.test(text) && text !== text.toUpperCase()) return text;   // already a word ("Monday")
        // Indicator and market acronyms stay capitals ("PRICE_ABOVE_EMA" -> "Price above EMA").
        const words = text.split(/[_-]+/).map(w => (StrategyUI.ENUM_ACRONYMS.has(w.toUpperCase())
            ? w.toUpperCase() : w.toLowerCase())).join(' ');
        return words.charAt(0).toUpperCase() + words.slice(1);
    }

    static ENUM_ACRONYMS = new Set(['EMA', 'SMA', 'RSI', 'ORB', 'VIX', 'DTE', '0DTE', '1DTE', 'ATM', 'OTM', 'ITM',
        'SPX', 'FOMC', 'CPI', 'NFP', 'OPEX', 'GEX', 'IV', 'TP', 'SL', 'PT']);

    /**
     * The text of a select option of parameter ``name``: structures by their
     * catalog name ("Put credit spread"), exit methods by their label, other
     * enums in words ("SUPER_AGGRESSIVE" -> "Super aggressive"). The value
     * (and what is saved) stays the catalog spelling.
     */
    optionLabel(name, option) {
        const value = String(option ?? '');
        if (['STRUCTURE', 'LOWER_STRUCTURE', 'UPPER_STRUCTURE'].includes(name)) return this.structureLabel(value);
        if (name === 'EXIT_METHOD') return this.exitMethodLabel(value);
        if (value === 'true' || value === 'false') return value === 'true' ? 'Yes' : 'No';
        const words = StrategyUI.humanizeEnum(value);
        return words.charAt(0).toUpperCase() + words.slice(1);
    }

    /**
     * A stored parameter for reading (run detail): the catalog label and
     * unit, lists as a comma list, weekday sets as days and enum values in
     * words. ``params`` (the whole set) resolves method-dependent units.
     * Returns {label, text, unit, raw}, plain strings.
     */
    paramDisplay(name, value, params = {}) {
        const def = this.catalogDefinitions()[name] || null;
        const label = this.paramLabel(name);
        const raw = typeof value === 'string' ? value : JSON.stringify(value);
        const unit = def ? this.unitFor(def, params) : null;
        const numeric = typeof value === 'number'
            || (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value)));
        let text;
        if (value === null || value === undefined || value === '') {
            text = '(not set)';
        } else if (name === 'DAYS_OF_WEEK') {
            const ix = StrategyUI.decodeDays(value);
            text = ix ? StrategyUI.daysLabel(ix) : (Array.isArray(value) ? value.join(', ') : String(value));
        } else if (name === 'EXIT_METHOD') {
            text = this.exitMethodLabel(String(value));
        } else if (['STRUCTURE', 'LOWER_STRUCTURE', 'UPPER_STRUCTURE'].includes(name)) {
            text = this.structureLabel(value);
        } else if (typeof value === 'boolean' || (def && def.param_type === 'boolean')) {
            text = StrategyUI.isTruthy(value) ? 'Yes' : 'No';
        } else if (def && def.param_type === 'graduated') {
            // "(30,-200),(60,-100)" as written (the list form too); the sign is the user's.
            text = this.formatGraduated(value);
        } else if (Array.isArray(value)) {
            text = value.map(v => (v !== null && typeof v === 'object' ? JSON.stringify(v) : String(v))).join(', ');
        } else if (value !== null && typeof value === 'object') {
            text = JSON.stringify(value);
        } else if (numeric) {
            // Binary float noise of a computed value (0.1 + 0.02 -> 0.12000000000000001) is not shown.
            const shown = typeof value === 'number' && !Number.isInteger(value)
                ? String(Number(value.toPrecision(12))) : String(value).trim();
            const suffix = { percent: ' %', delta: ' \u0394', points: ' pts', minutes: ' min' }[unit];
            if (unit === 'usd') {
                // Dollars with cents ($0.50, $2.00), more decimals only when the value has them.
                const amount = Number(shown);
                const places = Math.max(2, (shown.split('.')[1] || '').replace(/e.*$/i, '').length);
                text = `${amount < 0 ? '-' : ''}$${Math.abs(amount).toFixed(Math.min(places, 6))}`;
            } else {
                text = suffix ? `${shown}${suffix}` : shown;
            }
        } else if (def && (def.param_type === 'select' || Array.isArray(def.options))) {
            text = StrategyUI.humanizeEnum(value);
        } else {
            text = String(value);
        }
        return { label, text, unit, raw };
    }

    /** The Exit Method dropdown's option text per method. */
    static EXIT_METHOD_LABELS = {
        standard: 'Standard (fixed profit target + stop loss)',
        trailing_profit: 'Trailing profit (WhisperTrades: arm at ARM%, trail at Trail%)',
        trailing_stop: 'Trailing stop (custom: trail from entry, no ARM)',
        graduated_tp: 'Graduated take profit % (up to minute, profit % steps)',
        graduated_sl: 'Graduated stop loss % (up to minute, negative loss % steps)',
    };

    exitMethodLabel(value) {
        return StrategyUI.EXIT_METHOD_LABELS[value] || value;
    }

    /** A method as messages name it: its dropdown text without the note ("Graduated stop loss %"). */
    static exitMethodShortLabel(value) {
        const label = StrategyUI.EXIT_METHOD_LABELS[String(value ?? '').trim().toLowerCase()];
        return label ? label.replace(/\s*\(.*$/, '') : StrategyUI.humanizeEnum(value);
    }

    /**
     * The exit method a parameter set runs with. Rows that predate EXIT_METHOD
     * carry only the legacy USE_TRAILING_STOP toggle, which CONTRACT.md maps to
     * trailing_profit (ARM_PCT / TRAIL_PCT kept).
     */
    strategyExitMethod(params) {
        const method = String((params || {}).EXIT_METHOD || '').trim().toLowerCase();
        if (method) return method;
        return StrategyUI.isTruthy((params || {}).USE_TRAILING_STOP) ? 'trailing_profit' : 'standard';
    }

    /** True when the row relies on the legacy toggle (no explicit EXIT_METHOD). */
    isLegacyTrailing(values) {
        const v = values || {};
        return !Object.prototype.hasOwnProperty.call(v, 'EXIT_METHOD')
            && StrategyUI.isTruthy(v.USE_TRAILING_STOP);
    }

    // ----- Builder (create / edit) -----

    openBuilder(uuid) {
        const modal = document.getElementById('strategyBuilderModal');
        const form = document.getElementById('strategyBuilderForm');
        document.getElementById('validationResult').innerHTML = '';

        form.reset();
        this._builderNotices = [];
        this._pendingChecks = [];
        this._lastStructure = null;
        this.clearBuilderPreview();
        document.getElementById('sbUuid').value = uuid || '';
        document.getElementById('strategyBuilderTitle').textContent = uuid ? 'Edit Strategy' : 'New Strategy';
        this.renderProvenance('builderProvenance', uuid ? this.strategies.find(x => x.id === uuid) : null);
        const sel = document.getElementById('sbSignalType');
        const hint = document.getElementById('sbSignalTypeHint');

        this._builderValues = {};
        this._touchedParams = new Set();   // parameters the user edited, added or removed in this builder
        this._setAsideTarget = undefined;  // the untouched Profit Target % graduated take profit set aside

        if (uuid) {
            const s = this.strategies.find(x => x.id === uuid);
            if (!s) {
                alertModal.show('Edit Strategy', 'This strategy is no longer in the library. Reload the page.');
                return;
            }
            this._builderMode = 'edit';
            this._editingStrategy = StrategyUI.clone(s);
            document.getElementById('sbName').value = s.name;
            document.getElementById('sbStrategyId').value = s.strategy_id;
            document.getElementById('sbStrategyId').readOnly = true; // id is fixed after creation

            // The saved definition is shown exactly as stored: nothing is seeded,
            // canonicalised or removed on open, so Save without edits sends the
            // same parameters back.
            this._builderValues = StrategyUI.clone(s.parameters || {});
            // Number spellings JavaScript would not reproduce (e.g. 5.0 -> 5),
            // recorded by api.js, so an unedited value is re-sent verbatim.
            this._rawNumbers = Object.assign({}, ApiClient.rawNumbersOf(s.parameters));

            const modelKey = this.resolveModelKey(s.signal_type);
            this.setSignalSelect(s.signal_type, modelKey);
            // The backend keeps a saved row's entry model on update, so offering
            // a change here would be discarded silently.
            sel.disabled = true;
            this._currentModel = modelKey;
            if (hint) {
                hint.textContent = 'The entry model is fixed once a strategy is saved. '
                    + 'Create a new strategy to use a different model.';
            }
            if (modelKey && modelKey !== s.signal_type) {
                this.addNotice('info', `Saved entry model "${s.signal_type}" is an alias of `
                    + `"${this.entryModelLabel(modelKey)}" and is kept as saved.`);
            } else if (!modelKey) {
                this.addNotice('warn', `Saved entry model "${s.signal_type}" is not one of the backend's `
                    + 'entry models. It is kept as saved.');
            }

            this.populateStructureSelect(modelKey, this._builderValues.STRUCTURE);
            if (!this._builderValues.STRUCTURE) {
                this.noteMissingStructure();
            } else if (!this.allowedStructures(modelKey).includes(String(this._builderValues.STRUCTURE))) {
                this.addNotice('warn', `The saved structure "${this._builderValues.STRUCTURE}" is not offered `
                    + `for ${this.entryModelLabel(modelKey)}. It is kept as saved; the backend may reject it.`,
                'structure-invalid');
            }
            if (this.isLegacyTrailing(this._builderValues)) {
                this.addNotice('info', 'Saved with the legacy USE_TRAILING_STOP = true. It runs as '
                    + 'Trailing profit (ARM % / Trail %) and is kept as saved unless you change the exit method.');
            }
        } else {
            this._builderMode = 'new';
            this._editingStrategy = null;
            this._rawNumbers = {};
            document.getElementById('sbStrategyId').readOnly = false;
            sel.disabled = false;
            sel.querySelectorAll('option[data-extra]').forEach(o => o.remove());
            if (sel.selectedOptions[0] && sel.selectedOptions[0].disabled) {
                const usable = [...sel.options].find(o => !o.disabled);
                if (usable) sel.value = usable.value;
            }
            this.updateSignalHint();
            this._currentModel = null;
            // A new strategy starts from the chosen entry model's defaults and the
            // base template; the structure is chosen explicitly.
            this.applyEntryModel(sel.value);
            StrategyUI.BASE_REQUIRED.forEach((name) => {
                if (this._builderValues[name] === undefined && this.catalogDefinitions()[name]) {
                    this._builderValues[name] = this.defaultValueFor(name);
                }
            });
            this.populateStructureSelect(sel.value, '');
            this.applyExitMethod('standard');
        }

        this.updateStrategyIdHint();
        this.renderBuilderTabs();
        modalManager.open(modal, {
            initialFocus: '#sbName',
            onRequestClose: () => this.requestCloseBuilder(),
        });
        this._builderSnapshot = this.builderSnapshot();
    }

    /** Everything Save would send, to tell whether the builder has unsaved edits. */
    builderSnapshot() {
        const val = (id) => {
            const el = document.getElementById(id);
            return el ? el.value : '';
        };
        // Key order does not matter: removing and re-adding a parameter with
        // the same value is not an edit.
        const params = this.collectBuilderParams();
        return JSON.stringify({
            name: val('sbName'),
            id: val('sbStrategyId'),
            signal: val('sbSignalType'),
            structure: val('sbStructure'),
            params: Object.keys(params).sort().map(k => [k, params[k]]),
        });
    }

    hasUnsavedBuilderChanges() {
        return this._builderSnapshot !== undefined && this.builderSnapshot() !== this._builderSnapshot;
    }

    /** Close from Esc / backdrop / the close button: ask before discarding edits. */
    async requestCloseBuilder() {
        if (this._closePrompt) return;
        if (this.hasUnsavedBuilderChanges()) {
            this._closePrompt = true;
            try {
                const discard = await alertModal.confirm('Discard changes?',
                    'The strategy has unsaved changes. Close the builder and discard them?',
                    { danger: true, okLabel: 'Discard', cancelLabel: 'Keep editing' });
                if (!discard) return;
            } finally {
                this._closePrompt = false;
            }
        }
        this.closeBuilder();
    }

    /** Close unconditionally (after Save, or when the caller decided). */
    closeBuilder() {
        this._builderSnapshot = undefined;
        modalManager.close('strategyBuilderModal');
    }

    /** Show a notice above the editor; a keyed notice replaces the previous one with that key. */
    addNotice(level, text, key = null) {
        if (key) this._builderNotices = this._builderNotices.filter(n => n.key !== key);
        this._builderNotices.push({ level, text, key });
        this.renderNotices();
    }

    /** Drop the notice with this key (no-op when none is shown). */
    removeNotice(key) {
        const before = this._builderNotices.length;
        this._builderNotices = this._builderNotices.filter(n => n.key !== key);
        if (this._builderNotices.length !== before) this.renderNotices();
    }

    renderNotices() {
        const host = document.getElementById('builderNotices');
        if (!host) return;
        host.innerHTML = '';
        this._builderNotices.forEach((n) => {
            const p = document.createElement('p');
            p.className = `builder-notice notice-${n.level === 'warn' ? 'warn' : 'info'}`;
            p.textContent = n.text;
            host.appendChild(p);
        });
    }

    updateStrategyIdHint() {
        const input = document.getElementById('sbStrategyId');
        const hint = document.getElementById('sbStrategyIdHint');
        if (!input) return;
        const value = input.value.trim();
        const problem = input.readOnly ? null : StrategyUI.strategyIdProblem(value);
        const bad = !!problem;
        input.classList.toggle('input-invalid', bad);
        if (bad) input.setAttribute('aria-invalid', 'true');
        else if (!input.dataset.fieldMarked) input.removeAttribute('aria-invalid');
        if (hint) {
            hint.textContent = bad
                ? problem
                : `Letters, digits, underscores and dashes, at most ${StrategyUI.STRATEGY_ID_MAX} characters. Fixed once saved.`;
            hint.classList.toggle('hint-error', bad);
        }
    }

    /**
     * Render the parameter editor as labelled sections - Entry, Exit / Risk and
     * Position. Within each, parameters already in use are listed (grouped by
     * catalog section) under an "Add parameter" menu offering only supported
     * params from that same category.
     */
    renderBuilderTabs() {
        const host = document.getElementById('paramEditor');
        if (!host) return;
        host.innerHTML = '';
        // Rows were added or removed: the last backend answer no longer applies.
        this.clearServerChecks();
        this.renderNotices();
        this.markPreviewStale();

        const defs = this.catalogDefinitions();
        const groups = this.catalogGroups();
        const categoryOrder = ['entry', 'exit', 'position'];
        const groupLabel = { entry: 'Entry', exit: 'Exit / Risk', position: 'Position' };
        const values = this._builderValues || {};

        // Legacy rows: the stored USE_TRAILING_STOP is presented as the exit
        // method it runs as, instead of a second "trailing" toggle row.
        const legacyTrail = this.isLegacyTrailing(values);
        const used = new Set(Object.keys(values).filter(n => n !== 'STRUCTURE'));
        if (legacyTrail) {
            used.add('EXIT_METHOD');
            used.delete('USE_TRAILING_STOP');
        }

        categoryOrder.forEach((category) => {
            const section = document.createElement('section');
            section.className = 'param-category';
            section.dataset.category = category;

            const heading = document.createElement('h4');
            heading.className = 'param-category-title';
            heading.textContent = groupLabel[category] || (groups[category] ? groups[category].label : category);
            section.appendChild(heading);

            if (category === 'entry') {
                const gate = document.createElement('div');
                gate.id = 'builderGateHint';
                section.appendChild(gate);
            }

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
                    return StrategyUI.compareParams(a, b);
                });

            const structure = this.builderStructure();
            const notOffered = { platform: [], model: [], structure: [] };
            const unused = inCategory
                .filter(name => !used.has(name))
                .filter((name) => {
                    const why = this.addMenuExclusion(name, values, structure);
                    if (notOffered[why]) notOffered[why].push(name);
                    return why === null;
                });

            // Add-parameter menu first, so it is reachable without scrolling.
            const addBox = document.createElement('div');
            addBox.className = 'param-add-row';
            if (unused.length) {
                const select = document.createElement('select');
                select.className = 'param-add-select';
                select.setAttribute('aria-label', `Add ${groupLabel[category]} parameter`);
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
                    select.value = '';
                    if (name === 'EXIT_METHOD') {
                        this.applyExitMethod(this.defaultValueFor('EXIT_METHOD') || 'standard');
                        return;
                    }
                    this._builderValues[name] = this.defaultValueFor(name);
                    this.touchParam(name);
                    // Rows that bring others (an Avoid switch, a filter switch...) re-render through afterParamChange.
                    if (!this.afterParamChange(name, { added: true })) this.renderBuilderTabs();
                    const added = document.querySelector(`#paramEditor .param-row[data-param="${CSS.escape(name)}"] .param-value`);
                    if (added) added.focus();
                });
                addBox.appendChild(select);
            } else {
                // Shown in place of the menu; the rows below stay editable.
                const note = document.createElement('p');
                note.className = 'empty-note';
                note.textContent = 'All supported parameters for this category are in use.';
                addBox.appendChild(note);
            }
            // What the menu leaves out, and why (the tooltip lists them).
            const left = [
                [notOffered.platform, 'not available on the 0dtespx platform or not used by the generator'],
                [notOffered.model, `for another entry model, not ${this.entryModelLabel(this._currentModel || '') || 'this one'}`],
                [notOffered.structure, `legs or wings ${structure ? this.structureLabel(structure) : 'this structure'} does not have`],
            ].filter(([names]) => names.length);
            if (left.length) {
                const hint = document.createElement('small');
                hint.className = 'field-hint param-add-hidden';
                const count = left.reduce((n, [names]) => n + names.length, 0);
                hint.textContent = `${count} setting${count === 1 ? ' is' : 's are'} not offered here: `
                    + `${left.map(([names, why]) => `${names.length} ${why}`).join('; ')}.`;
                hint.title = left.map(([names, why]) => `${why[0].toUpperCase()}${why.slice(1)}: `
                    + names.map(n => this.paramLabel(n)).join(', ')).join('\n');
                addBox.appendChild(hint);
            }
            section.appendChild(addBox);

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
                    const row = (name === 'EXIT_METHOD' && legacyTrail)
                        ? this.buildLegacyExitMethodRow(defs.EXIT_METHOD || {})
                        : this.buildParamRow(name, values[name], defs[name] || {});
                    block.appendChild(row);
                });
                section.appendChild(block);
            });

            host.appendChild(section);
        });

        // Saved parameters the catalog does not know are listed, never dropped.
        const unknown = Object.keys(values).filter(n => n !== 'STRUCTURE' && !defs[n]);
        this.syncEntryModeUI();
        if (unknown.length) {
            const section = document.createElement('section');
            section.className = 'param-category';
            section.dataset.category = 'unknown';
            const heading = document.createElement('h4');
            heading.className = 'param-category-title';
            heading.textContent = 'Not in the parameter catalog';
            section.appendChild(heading);
            const note = document.createElement('p');
            note.className = 'builder-notice notice-warn';
            note.textContent = 'These saved parameters are unknown to the catalog. They are kept as '
                + 'saved; the backend may reject them. Remove them to save without them.';
            section.appendChild(note);
            unknown.sort().forEach(name => section.appendChild(this.buildUnknownParamRow(name, values[name])));
            host.appendChild(section);
        }

        this.refreshGateHint();
    }


    /**
     * What an empty number field means, from its catalog description
     * ("Empty = by delta", "0 or empty = off", "Empty = no bound"), as
     * "empty = ..."; "empty = off" when the description does not say.
     */
    static emptyMeaning(def) {
        const text = String((def && def.description) || '');
        const m = /\b(?:empty(?: or 0)?|0 or empty)\s*=\s*([^.;()]+)/i.exec(text);
        const meaning = m ? m[1].trim().replace(/\s+/g, ' ') : '';
        return `empty = ${meaning && meaning.length <= 40 ? meaning : 'off'}`;
    }

    emptyValueFor(def) {
        const type = def.param_type || 'number';
        if (type === 'boolean') return false;
        if (type === 'select' && def.options && def.options.length) return def.options[0];
        if (type === 'list') return [];
        if (type === 'string') return '';
        return 0;
    }

    buildParamHead(name, def) {
        const head = document.createElement('div');
        head.className = 'param-head';

        const label = document.createElement('label');
        label.className = 'param-label';
        label.textContent = this.valueLabel(name, def, this._builderValues);
        label.title = `${name} \u2014 ${def.description || ''}`;
        head.appendChild(label);

        const chip = this.builderUnitChip(name, def, this._builderValues);
        if (chip) head.appendChild(chip);

        // The definition's own category wins: the server whitelists can lag behind
        // a category change (the long call width pair shipped as Custom that way).
        let badgeCategory = (def && def.category === 'whispertrades')
            ? 'whispertrades'
            : (this.paramCatalog && (this.paramCatalog.whispertrades || []).includes(name)
                ? 'whispertrades'
                : 'non_whispertrades');
        // EXIT_METHOD is a WhisperTrades setting only for the methods WT has.
        if (name === 'EXIT_METHOD') {
            badgeCategory = StrategyUI.CUSTOM_EXIT_METHODS.includes(this.strategyExitMethod(this._builderValues))
                ? 'non_whispertrades' : 'whispertrades';
        }
        const badge = document.createElement('span');
        badge.className = `badge badge-sm badge-${badgeCategory === 'whispertrades' ? 'whispertrades' : 'non-whispertrades'}`;
        badge.textContent = badgeCategory === 'whispertrades' ? 'WT' : 'Custom';
        badge.title = badgeCategory === 'whispertrades'
            ? 'This parameter maps to a WhisperTrades bot setting'
            : 'Computed by this backtester; not a native WhisperTrades setting';
        head.appendChild(badge);
        return head;
    }

    /**
     * A <select> over `options` showing exactly the held value: the matching
     * option (case-insensitive), or an extra marked option when nothing matches.
     */
    buildOptionSelect(options, value, labelFn) {
        const input = document.createElement('select');
        (options || []).forEach(o => {
            const opt = document.createElement('option');
            opt.value = String(o);
            opt.textContent = labelFn ? labelFn(o) : String(o);
            input.appendChild(opt);
        });
        if (value === undefined || value === null || value === '') {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '(not set)';
            opt.dataset.extra = '1';
            input.insertBefore(opt, input.firstChild);
            input.value = '';
            return input;
        }
        const hit = StrategyUI.matchOption(options || [], value);
        if (hit !== null) {
            input.value = String(hit);
        } else {
            const opt = document.createElement('option');
            opt.value = String(value);
            opt.textContent = `${value} (not a valid option)`;
            opt.dataset.extra = '1';
            input.appendChild(opt);
            input.value = String(value);
            input.classList.add('input-invalid');
        }
        return input;
    }

    formatGraduated(value) {
        if (Array.isArray(value)) {
            return value.map(pair => (Array.isArray(pair) ? `(${pair.join(',')})` : String(pair))).join(',');
        }
        return value == null ? '' : String(value);
    }

    buildParamRow(name, value, def) {
        if (def.deprecated) return this.buildDeprecatedParamRow(name, value, def);
        const type = def.param_type || 'number';
        const row = document.createElement('div');
        row.className = 'param-row';
        row.dataset.param = name;
        row.appendChild(this.buildParamHead(name, def));

        let input;
        const numberText = value == null ? '' : String(value).trim();
        const numericOk = numberText === '' || Number.isFinite(Number(numberText));
        if (type === 'boolean') {
            // true/false (or their string/0-1 spellings) show as such; anything
            // else is shown as the raw stored value, marked invalid.
            let shown = value;
            if (StrategyUI.isTruthy(value)) shown = 'true';
            else if (value === false || value === 0 || String(value).trim().toLowerCase() === 'false') shown = 'false';
            input = this.buildOptionSelect(['true', 'false'], shown, o => (o === 'true' ? 'Yes' : 'No'));
        } else if (name === 'EXIT_METHOD') {
            input = this.buildOptionSelect(def.options || [], value, (o) => this.exitMethodLabel(o));
        } else if (type === 'select' && def.options && def.options.length) {
            input = this.buildOptionSelect(def.options, value, (o) => this.optionLabel(name, o));
        } else if (type === 'list') {
            input = document.createElement('input');
            input.type = 'text';
            input.placeholder = 'comma-separated';
            input.value = Array.isArray(value) ? value.join(', ') : (value == null ? '' : String(value));
        } else if (type === 'string' || type === 'graduated') {
            input = document.createElement('input');
            input.type = 'text';
            input.placeholder = type === 'graduated' ? this.graduatedPlaceholder(name, this.exitStructures())
                : (def.unit === 'time' ? 'HH:MM' : '');
            if (def.unit === 'time' && (def.default === null || def.default === undefined)) {
                input.placeholder = name === 'EXIT_TIME' ? 'HH:MM or h:mm PM, 09:32-15:59 (empty = off)'
                    : 'HH:MM or h:mm AM/PM (empty = off)';
            }
            input.value = type === 'graduated' ? this.formatGraduated(value) : (value == null ? '' : String(value));
        } else if (!numericOk) {
            // A number input would display a non-numeric stored value as empty.
            input = document.createElement('input');
            input.type = 'text';
            input.value = String(value);
            input.classList.add('input-invalid');
            input.title = 'The stored value is not a number';
        } else {
            input = document.createElement('input');
            input.type = 'number';
            input.step = 'any';
            if (def.min_value != null) input.min = String(def.min_value);
            if (def.max_value != null) input.max = String(def.max_value);
            input.value = numberText;
            // Empty is "off" (or what the catalog says it means: "by delta",
            // "no bound"); 0 is a value (a bound at 0), shown as 0.
            if (def.default === null || def.default === undefined) input.placeholder = StrategyUI.emptyMeaning(def);
        }
        input.className = (input.className ? input.className + ' ' : '') + 'param-value';
        input.dataset.param = name;
        row.appendChild(input);

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-sm param-remove';
        removeBtn.title = 'Remove parameter';
        removeBtn.textContent = '\u00d7';
        removeBtn.addEventListener('click', () => {
            delete this._builderValues[name];
            this.touchParam(name);
            this.afterParamRemoved(name);
            this.renderBuilderTabs();
        });
        row.appendChild(removeBtn);
        this.labelParamControls(row, input, removeBtn, name);

        input.addEventListener('change', () => {
            if (name === 'EXIT_METHOD') {
                // The related params are captured (not merely shown) when the method
                // changes; other methods' params are swapped out so a stale stop
                // schedule can never silently affect the run.
                this.applyExitMethod(input.value);
                return;
            }
            this._builderValues[name] = this.parseInputValue(input, type, def);
            this.touchParam(name);
            this.clearServerChecks(name);
            this.refreshDependentUnits(name);
            if (type === 'graduated') delete row.dataset.typing;
            if (input.tagName === 'SELECT') {
                input.querySelectorAll('option[data-extra]').forEach(o => {
                    if (o.value !== input.value) o.remove();
                });
                input.classList.toggle('input-invalid',
                    !!input.querySelector(`option[data-extra][value="${CSS.escape(input.value)}"]`));
            }
            if (StrategyUI.EXIT_METHOD_INTERNAL.includes(name)) {
                this.renderBuilderTabs();
                return;
            }
            if (this.afterParamChange(name)) return;
            this.markPreviewStale();
            this.refreshGateHint();
            // Profit Target % / Stop Loss % show in the graduated "Reads as" line.
            this.refreshGraduatedHelp();
        });

        const note = this.paramRowNote(name);
        if (note) row.appendChild(note);
        if (type === 'graduated') this.attachGraduatedHelp(row, input, name);
        return row;
    }

    /**
     * The visible help under a GRADUATED_TP / GRADUATED_SL field: a two-line
     * hint for the chosen structure (graduatedHint) and the "Reads as" line
     * of the typed schedule, updated while typing (refreshGraduatedHelp).
     * Both describe the field (aria-describedby).
     */
    attachGraduatedHelp(row, input, name) {
        const hint = document.createElement('small');
        hint.className = 'param-row-note graduated-hint';
        hint.id = this.nextFieldId('hint', name);
        const reading = document.createElement('small');
        reading.className = 'param-row-note graduated-reading';
        reading.id = this.nextFieldId('reading', name);
        reading.hidden = true;
        row.append(hint, reading);
        input.setAttribute('aria-describedby', `${hint.id} ${reading.id}`);
        input.addEventListener('input', () => {
            row.dataset.typing = '1';
            this.refreshGraduatedHelp(row);
        });
        // Left without a change (no commit): the entered value's messages return.
        input.addEventListener('blur', () => {
            if (row.dataset.typing !== '1') return;
            delete row.dataset.typing;
            this.refreshGraduatedHelp(row);
        });
        this.refreshGraduatedHelp(row);
    }

    /**
     * Follow-ups of an edited parameter that change which rows exist; true
     * when the editor was re-rendered. An Avoid switch shows its Days Before /
     * After rows (at 0 / 0, the event day only) and hides untouched ones when
     * switched off; Max Entries Per Day above 1 brings the Minutes Between
     * Positions cooldown (offered only then); an EMA / SMA / RSI filter
     * switched on brings its mode row (the model's default mode, else the
     * catalog's None, which is marked: the filter checks nothing then). A
     * strike rule given a value replaces the delta of the strikes it places
     * (applyStrikeRule); emptied, it hands them back (releaseStrikeRule).
     * ``added``: the row was just added from the menu (at its default).
     */
    afterParamChange(name, { added = false } = {}) {
        const v = this._builderValues;
        const defs = this.catalogDefinitions();
        let changed = false;
        if (StrategyUI.isStrikeRule(name)) {
            if (StrategyUI.isSet(v, name)) this.applyStrikeRule(name);
            else if (!added) this.releaseStrikeRule(name);
            changed = true; // the strike rows and the add menu follow the rule
        }
        const event = /^AVOID_(FOMC|CPI|NFP)$/.exec(name);
        if (event) {
            const days = [`${event[1]}_DAYS_BEFORE`, `${event[1]}_DAYS_AFTER`].filter(d => defs[d]);
            if (StrategyUI.isTruthy(v[name])) {
                days.forEach((d) => {
                    if (v[d] === undefined) {
                        v[d] = this.defaultValueFor(d);
                        changed = true;
                    }
                });
            } else {
                days.forEach((d) => {
                    if (d in v && (v[d] === null || Number(v[d]) === 0)) {
                        delete v[d];
                        changed = true;
                    }
                });
            }
            changed = true; // the switch's own note and the add menu change too
        }
        if (name === 'MAX_DAILY_TRADES') {
            const many = Number(v.MAX_DAILY_TRADES) > 1;
            if (many && v.MINUTES_BETWEEN_POSITIONS === undefined && defs.MINUTES_BETWEEN_POSITIONS) {
                v.MINUTES_BETWEEN_POSITIONS = this.defaultValueFor('MINUTES_BETWEEN_POSITIONS');
            }
            changed = true; // the add menu offers the cooldown only with more than one entry
        }
        if (/^CENTER_(CALL|PUT)_DELTA$/.test(name)) changed = true;
        // A moving-average / RSI filter switched on shows its mode row: with
        // the mode at None the filter checks nothing (the row is marked).
        const mode = StrategyUI.FILTER_MODE_PARAMS[name];
        if (mode && StrategyUI.isTruthy(v[name]) && v[mode] === undefined && defs[mode]) {
            const model = this.entryModel(this._currentModel);
            const modelMode = model && model.defaults ? model.defaults[mode] : undefined;
            v[mode] = modelMode !== undefined ? this.canonicalEnum(mode, StrategyUI.clone(modelMode)) : this.defaultValueFor(mode);
            changed = true;
        }
        if (!changed) return false;
        this.rerenderKeepingFocus();
        return true;
    }

    /** Re-render the editor and put the focus back on the same control. */
    rerenderKeepingFocus() {
        const active = document.activeElement;
        const row = active && active.closest ? active.closest('#paramEditor .param-row[data-param]') : null;
        const param = row ? row.dataset.param : null;
        const cls = active && active.classList && active.classList.contains('param-remove') ? '.param-remove' : '.param-value';
        this.renderBuilderTabs();
        if (param) {
            const again = document.querySelector(`#paramEditor .param-row[data-param="${CSS.escape(param)}"] ${cls}`);
            if (again) again.focus();
        }
    }

    /** A short explanation under a row whose meaning depends on other settings. */
    paramRowNote(name) {
        const event = /^AVOID_(FOMC|CPI|NFP)$/.exec(name);
        if (!event) return this.gateRowNote(name);
        const defs = this.catalogDefinitions();
        const before = `${event[1]}_DAYS_BEFORE`;
        const after = `${event[1]}_DAYS_AFTER`;
        if (!defs[before] && !defs[after]) return null;
        const note = document.createElement('small');
        note.className = 'param-row-note';
        note.textContent = StrategyUI.isTruthy((this._builderValues || {})[name])
            ? `The window is ${this.paramLabel(before)} to ${this.paramLabel(after)} (0 / 0 = the event day only).`
            : `${this.paramLabel(before)} / ${this.paramLabel(after)} need this switch on; they are offered once it is.`;
        return note;
    }

    /**
     * A threshold of the model's default gate (iv: VIX_MIN 15 / VIX_MAX 35):
     * without the row the backend applies the model default, so "no floor" or
     * "no cap" is the neutral value, never a removed row.
     */
    gateRowNote(name) {
        const model = this.entryModel(this._currentModel);
        const neutral = StrategyUI.NEUTRAL_GATE_VALUES[name];
        if (!model || neutral === undefined || !Array.isArray(model.gate_defaults)
            || !model.gate_defaults.includes(name) || !model.defaults || model.defaults[name] === undefined) return null;
        const note = document.createElement('small');
        note.className = 'param-row-note';
        note.textContent = `Without this row the ${model.label} default ${model.defaults[name]} applies; `
            + `${neutral} means no ${/_MIN$/.test(name) ? 'floor' : 'cap'}.`;
        return note;
    }

    /**
     * A stored deprecated parameter: read-only, with what it means now (the
     * legacy move filters fold into the signed Min / Max bounds on save).
     * Removable; never offered by the add menu.
     */
    buildDeprecatedParamRow(name, value, def) {
        const row = document.createElement('div');
        row.className = 'param-row param-row-deprecated';
        row.dataset.param = name;
        row.dataset.deprecated = '1';
        row.appendChild(this.buildParamHead(name, def));
        const input = document.createElement('input');
        input.type = 'text';
        input.readOnly = true;
        input.className = 'param-value';
        input.dataset.param = name;
        input.value = value === null || value === undefined ? '' : (typeof value === 'string' ? value : JSON.stringify(value));
        row.appendChild(input);
        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-sm param-remove';
        removeBtn.title = 'Remove this legacy parameter';
        removeBtn.textContent = '\u00d7';
        removeBtn.addEventListener('click', () => {
            delete this._builderValues[name];
            this.clearServerChecks(name);
            this.renderBuilderTabs();
        });
        row.appendChild(removeBtn);
        this.labelParamControls(row, input, removeBtn, name);
        const note = document.createElement('small');
        note.className = 'param-row-note';
        const bounds = StrategyUI.LEGACY_MOVE_BOUNDS[name];
        if (bounds) {
            const folded = StrategyUI.legacyMoveBound(name, value);
            note.textContent = `Legacy, read-only: folded into the new bounds when saved (positive = `
                + `${this.paramLabel(bounds[0])}, negative = ${this.paramLabel(bounds[1])}; 0 = off, dropped)`
                + (folded ? `: this one becomes ${this.paramLabel(folded[0])} = ${folded[1]}.` : '.')
                + ' Set those bounds instead.';
        } else {
            note.textContent = `Legacy, read-only (kept as saved): ${def.description || 'deprecated parameter.'}`;
        }
        row.appendChild(note);
        return row;
    }

    /** EXIT_METHOD row for a legacy row that only stores USE_TRAILING_STOP = true. */
    buildLegacyExitMethodRow(def) {
        const row = document.createElement('div');
        row.className = 'param-row';
        row.dataset.param = 'EXIT_METHOD';
        row.dataset.legacy = 'USE_TRAILING_STOP';
        row.appendChild(this.buildParamHead('EXIT_METHOD', def));

        const options = def.options && def.options.length ? def.options : Object.keys(StrategyUI.EXIT_METHOD_REQUIRES);
        const input = this.buildOptionSelect(options, 'trailing_profit', (o) => this.exitMethodLabel(o));
        input.className = 'param-value';
        input.dataset.param = 'EXIT_METHOD';
        input.title = 'Stored as the legacy USE_TRAILING_STOP = true (runs as trailing_profit). '
            + 'Choosing a method stores EXIT_METHOD explicitly.';
        input.addEventListener('change', () => this.applyExitMethod(input.value));
        row.appendChild(input);

        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'btn btn-sm param-remove';
        removeBtn.title = 'Remove the trailing exit (drops USE_TRAILING_STOP)';
        removeBtn.textContent = '\u00d7';
        removeBtn.addEventListener('click', () => {
            delete this._builderValues.USE_TRAILING_STOP;
            delete this._builderValues.EXIT_METHOD;
            this.renderBuilderTabs();
        });
        row.appendChild(removeBtn);
        this.labelParamControls(row, input, removeBtn, 'EXIT_METHOD');

        const note = document.createElement('small');
        note.className = 'param-row-note';
        note.textContent = 'Legacy USE_TRAILING_STOP = true, kept as saved.';
        row.appendChild(note);
        return row;
    }

    buildUnknownParamRow(name, value) {
        const row = document.createElement('div');
        row.className = 'param-row param-row-unknown';
        row.dataset.param = name;
        const head = document.createElement('div');
        head.className = 'param-head';
        const label = document.createElement('label');
        label.className = 'param-label';
        label.textContent = name;
        head.appendChild(label);
        row.appendChild(head);
        const input = document.createElement('input');
        input.type = 'text';
        input.readOnly = true;
        input.className = 'param-value';
        input.value = JSON.stringify(value);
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
        this.labelParamControls(row, input, removeBtn, name);
        return row;
    }

    /** Parse an edited input. A cleared field yields null, which removes the param on save. */
    parseInputValue(input, type, def) {
        void def;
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
        const text = input.value.trim();
        return text === '' ? null : text;
    }


    /**
     * The parameters Save / Validate send: every value held by the builder
     * except fields the user cleared (null). Nothing is added or dropped
     * silently - unknown saved params are listed in the editor and sent as is.
     */
    collectBuilderParams() {
        const params = {};
        Object.keys(this._builderValues || {}).forEach(name => {
            const v = this._builderValues[name];
            if (v === null || v === undefined) return;
            params[name] = StrategyUI.clone(v);
        });
        return params;
    }

    /**
     * Seed an entry model into a NEW strategy. The previous model's own
     * parameters are handled explicitly: dropped when the new model does not
     * use them, re-seeded when they still hold the previous model's default,
     * kept when the user changed them. Returns the removed names.
     */
    applyEntryModel(newKey) {
        const values = this._builderValues || (this._builderValues = {});
        const prev = this._currentModel ? this.entryModel(this._currentModel) : null;
        const next = this.entryModel(newKey);
        const prevDefaults = (prev && prev.defaults) || {};
        const nextDefaults = (next && next.defaults) || {};
        const removed = [];

        Object.keys(prevDefaults).forEach((k) => {
            if (Object.prototype.hasOwnProperty.call(nextDefaults, k)) return;
            if (StrategyUI.BASE_REQUIRED.includes(k)) return; // every strategy keeps its entry window
            if (Object.prototype.hasOwnProperty.call(values, k)) {
                delete values[k];
                removed.push(k);
            }
        });
        Object.keys(nextDefaults).forEach((k) => {
            const seeded = this.canonicalEnum(k, StrategyUI.clone(nextDefaults[k]));
            if (!Object.prototype.hasOwnProperty.call(values, k) || values[k] === null) {
                values[k] = seeded;
                return;
            }
            const prevDefault = Object.prototype.hasOwnProperty.call(prevDefaults, k)
                ? this.canonicalEnum(k, prevDefaults[k])
                : undefined;
            if (prevDefault !== undefined && StrategyUI.sameValue(values[k], prevDefault)) {
                values[k] = seeded;
            }
        });
        this._currentModel = next ? newKey : null;
        return removed;
    }

    onEntryModelChange() {
        if (this._builderMode === 'edit') return; // select is disabled on edit
        const sel = document.getElementById('sbSignalType');
        const modelKey = sel.value;
        const prevKey = this._currentModel;
        if (prevKey && modelKey === prevKey) return; // the same model again: nothing changes
        const removed = this.applyEntryModel(modelKey);

        const structSel = document.getElementById('sbStructure');
        const current = structSel ? structSel.value : '';
        const allowed = this.allowedStructures(modelKey);
        let structureNote = '';
        if (current && !allowed.includes(current)) {
            this._lastStructure = current; // its legs are dropped when a new structure is chosen
            delete this._builderValues.STRUCTURE;
            structureNote = ` ${this.structureLabel(current)} is not available for this model; choose another structure.`;
            this.populateStructureSelect(modelKey, '');
        } else {
            this.populateStructureSelect(modelKey, current);
        }

        this.updateSignalHint();
        this.addNotice(structureNote ? 'warn' : 'info',
            `Entry model changed${prevKey ? ` from ${this.entryModelLabel(prevKey)}` : ''} to `
            + `${this.entryModelLabel(modelKey)}.`
            + (removed.length ? ` Removed the previous model's settings: ${removed.map(n => this.messageLabel(n)).join(', ')}.` : '')
            + structureNote, 'model');
        this.renderBuilderTabs();
    }

    /** The mode a filter switch needs to gate anything (None = the filter checks nothing). */
    static FILTER_MODE_PARAMS = { EMA_ENABLED: 'EMA_PRICE_MODE', SMA_ENABLED: 'SMA_PRICE_MODE', RSI_ENABLED: 'RSI_MODE' };

    /** "No gate" values of threshold-only entry filters (iv model). */
    static NEUTRAL_GATE_VALUES = {
        VIX_MIN: 0, VIX_MAX: 100, VOL_MOVE_PCT: 0,
        IV_RANK_MIN: 0, IV_RANK_MAX: 100, VIX_RANK_MIN: 0, VIX_RANK_MAX: 100, IV_MIN: 0,
    };

    /** A gate setting is active (backend entrymodels._switched_on): true, a non-zero number, a non-"off" text. */
    static switchedOn(value) {
        if (typeof value === 'boolean') return value;
        if (typeof value === 'number') return value !== 0;
        const text = String(value ?? '').trim().toLowerCase();
        if (['', '0', 'false', 'off', 'no', 'none'].includes(text)) return false;
        const n = Number(text);
        return Number.isFinite(n) ? n !== 0 : true;
    }

    /**
     * Whether an entry model's own gate is switched off in `values`, so the
     * strategy would enter like a plain fixed-time strategy. Models with an
     * enable flag (ORB_ENABLED, GEX_ENABLED, ENABLE_LOWER...) are off when every
     * flag is off; threshold-only models (iv) when every threshold is absent or
     * at its no-gate value. Returns null when the model gates entries.
     */
    modelGateStatus(modelKey, values) {
        if (!modelKey || modelKey === 'time') return null;
        const model = this.entryModel(modelKey);
        if (!model || !model.defaults) return null;
        // /api/signals names the settings that make up the model's gate
        // (gate_params). Without it, fall back to the model defaults minus the
        // entry window, which every model carries and which is never a gate.
        const published = Array.isArray(model.gate_params) ? model.gate_params.filter(Boolean) : [];
        const keys = published.length
            ? published
            : Object.keys(model.defaults).filter(k => !/^ENTRY_TIME_/.test(k));
        if (!keys.length) return null;
        const v = values || {};
        const defs = this.catalogDefinitions();
        const flags = keys.filter(k => /(_ENABLED$|^ENABLE_)/.test(k)
            && ((defs[k] || {}).param_type === 'boolean' || typeof model.defaults[k] === 'boolean'));
        const gateDefaults = Array.isArray(model.gate_defaults) ? model.gate_defaults : [];
        if (flags.length) {
            const given = k => Object.prototype.hasOwnProperty.call(v, k) && v[k] !== null && v[k] !== '';
            // The model's default gate (gate_defaults: trend's EMA_ENABLED,
            // EMA_LENGTH, EMA_PRICE_MODE) is dropped when its switch is written
            // off, or when another gate is switched on and none of the default
            // gate's settings is written (backend entrymodels.drops_default_gate).
            const switchFlag = flags.find(k => gateDefaults.includes(k));
            const dropsDefault = gateDefaults.length > 0 && (
                (switchFlag && given(switchFlag) && !StrategyUI.switchedOn(v[switchFlag]))
                || (!gateDefaults.some(given)
                    && keys.some(k => !gateDefaults.includes(k) && given(k) && StrategyUI.switchedOn(v[k]))));
            // Gates set by a value rather than a flag (trend's Daily SMA Days,
            // Daily RSI Period, EMA Crossover Fast Period): a published gate that
            // is no switch gates as soon as it is set (non-zero).
            const valueGates = published.filter(k => !flags.includes(k) && !gateDefaults.includes(k));
            const otherGates = valueGates.filter(k => given(k) && StrategyUI.switchedOn(v[k]));
            // An absent flag takes a default: the model's when /api/signals
            // lists it in gate_defaults (the backend fills it in unless the
            // default gate is dropped), else the model's or the catalog's.
            // Only when both agree is the effective value known.
            const state = (k) => {
                if (given(k)) return StrategyUI.isTruthy(v[k]) ? 'on' : 'off';
                if (gateDefaults.includes(k) && model.defaults[k] !== undefined) {
                    if (dropsDefault) return 'off';
                    return StrategyUI.isTruthy(model.defaults[k]) ? 'on' : 'off';
                }
                const modelOn = StrategyUI.isTruthy(model.defaults[k]);
                const catalogOn = StrategyUI.isTruthy((defs[k] || {}).default);
                if (modelOn && catalogOn) return 'on';
                if (!modelOn && !catalogOn) return 'off';
                return 'unset';
            };
            // A filter switched on gates only with a mode other than None
            // (backend entry.py: EMA / SMA price mode, RSI mode). The mode's
            // value: the definition's, else the model default (part of the
            // default gate, unless that is dropped), else the catalog's.
            const modeOf = (k) => {
                const m = StrategyUI.FILTER_MODE_PARAMS[k];
                if (!m) return null;
                let value;
                if (given(m)) value = v[m];
                else if (model.defaults[m] !== undefined && !(gateDefaults.includes(m) && dropsDefault)) value = model.defaults[m];
                else value = (defs[m] || {}).default;
                return { param: m, value, none: value === undefined || value === null
                    || String(value).trim() === '' || String(value).trim().toUpperCase() === 'NONE' };
            };
            const states = flags.map(state);
            const on = flags.filter((k, i) => states[i] === 'on');
            const gating = on.filter((k) => { const m = modeOf(k); return !m || !m.none; });
            if (gating.length || otherGates.length) return null;
            if (on.length) {
                // Switched on, but with no mode: the filter checks nothing.
                return { model, keys: on, modes: on.map(k => modeOf(k).param), kind: 'mode' };
            }
            if (states.includes('unset')) {
                return { model, keys: flags.filter((k, i) => states[i] === 'unset'), kind: 'unset' };
            }
            return { model, keys: flags, kind: 'flags', others: valueGates };
        }
        // Per bound: an absent threshold the backend fills from the model
        // (gate_defaults: iv's VIX_MIN 15 / VIX_MAX 35) is ON at that default,
        // so a missing bound is never "gate off". Only every effective
        // threshold at its no-gate value (VIX_MIN 0 with VIX_MAX 100) is off.
        const effective = (k) => {
            if (Object.prototype.hasOwnProperty.call(v, k) && v[k] !== null && v[k] !== '') return v[k];
            if (gateDefaults.includes(k) && model.defaults[k] !== undefined && model.defaults[k] !== null) {
                return model.defaults[k];
            }
            return undefined;
        };
        const active = keys.filter((k) => {
            const value = effective(k);
            if (value === undefined) return false;
            const neutral = StrategyUI.NEUTRAL_GATE_VALUES[k];
            if (neutral === undefined) return !(typeof value === 'boolean' && !value) && Number(value) !== 0;
            return Number(value) !== neutral;
        });
        if (active.length) return null;
        return { model, keys, kind: 'thresholds' };
    }

    gateHintText(status) {
        if (!status) return '';
        // A model defined by its filters (needs_gate: trend, iv) is refused by
        // the backend with every gate off; the others just run like 'time'.
        const refused = status.model.needs_gate
            ? ' The backend refuses this definition on Validate and Save until a gate is active.'
            : '';
        const lead = status.model.needs_gate ? `${status.model.label} needs an active gate: ` : `${status.model.label}: `;
        const names = status.keys.map(k => this.messageLabel(k));
        if (status.kind === 'flags') {
            const others = (status.others || []).map(k => this.messageLabel(k));
            return `${lead}its gate is switched off (${names.join(', ')} = off), `
                + 'so this strategy enters like a plain fixed-time strategy. Turn '
                + `${names.join(' or ')} on${others.length ? `, or set ${others.join(' or ')},` : ''} to use the model.${refused}`;
        }
        if (status.kind === 'mode') {
            const pairs = status.keys.map((k, i) => `${this.messageLabel(k)} is on but ${this.messageLabel(status.modes[i])} is None`);
            return `${lead}${pairs.join('; ')}, so ${status.keys.length === 1 ? 'that filter checks' : 'those filters check'} `
                + 'nothing and this strategy enters like a plain fixed-time strategy. Choose '
                + `${status.modes.map(m => this.messageLabel(m)).join(' or ')} (a price mode) to use the model.${refused}`;
        }
        if (status.kind === 'unset') {
            return `${lead}${names.join(', ')} is not set, and the model and catalog `
                + 'defaults disagree on whether the gate is on. Add it and turn it on to use the model '
                + '(off enters like a plain fixed-time strategy).';
        }
        const bounds = status.keys.map((k) => {
            const n = StrategyUI.NEUTRAL_GATE_VALUES[k];
            return n === undefined ? this.messageLabel(k) : `${this.messageLabel(k)} (no gate at ${n})`;
        });
        return `${lead}every gate is at its no-gate value, so this strategy enters like a `
            + `plain fixed-time strategy. Set at least one of ${bounds.join(', ')}.${refused}`;
    }

    /**
     * The entry-model gate, in one message where the gate is explained:
     * amber while the gate is off, red once Save refused it (or the backend
     * did: its own words, "Refused by the backend: ..."). A refusal goes as
     * soon as a gate is active again, without another Validate.
     */
    refreshGateHint() {
        const host = document.getElementById('builderGateHint');
        if (!host) return;
        const status = this.modelGateStatus(this._currentModel, this._builderValues);
        const isGate = c => c.fields.includes('_signal') && /needs an active/i.test(String(c.text));
        // The form's own gate problem goes once a gate is active; the
        // backend's refusal stays while the values are the ones it judged
        // (any edit forgets it: clearServerChecks), even when the form's
        // reading of the gate differs.
        if (!status) this._pendingChecks = (this._pendingChecks || []).filter(c => !isGate(c) || c.source === 'server');
        const text = this.gateHintText(status);
        const pending = (this._pendingChecks || []).filter(c => c.fields.includes('_signal'));
        const refusal = pending.find(c => isGate(c) && c.level === 'error' && c.source === 'server')
            || pending.find(c => isGate(c) && c.level === 'error');
        host.innerHTML = '';
        const paragraph = (level, words, source = null, title = null) => {
            const p = document.createElement('p');
            p.className = `builder-notice ${level === 'error' ? 'notice-error' : 'notice-warn'}`;
            if (source) p.dataset.source = source;
            p.textContent = words;
            if (title) p.title = title;
            host.appendChild(p);
        };
        if (refusal && refusal.source === 'server') {
            paragraph('error', `Refused by the backend: ${StrategyUI.userWarning(refusal.text)}`, 'server', refusal.text);
        } else if (text) {
            paragraph(refusal ? 'error' : 'warn', text, refusal ? refusal.source : null);
        }
        // Any other message about the entry model (not the gate) stays.
        pending.filter(c => !isGate(c)).forEach((c) => {
            paragraph(c.level, (c.source === 'server' && c.level === 'error' ? 'Refused by the backend: ' : '')
                + StrategyUI.userWarning(c.text), c.source || 'server', c.text);
        });
        this.renderFieldMessages();
    }

    // ---- Inline field messages ---------------------------------------------

    /** Strategy ID limits (backend models.py: the pattern and at most 128 characters). */
    static STRATEGY_ID_MAX = 128;

    /** Why a Strategy ID is refused, or null when it is fine (empty is "required", reported on Save). */
    static strategyIdProblem(value) {
        const text = String(value ?? '').trim();
        if (!text) return null;
        if (!StrategyUI.STRATEGY_ID_PATTERN.test(text)) {
            return 'Only letters, digits, underscores and dashes are allowed (no spaces).';
        }
        if (text.length > StrategyUI.STRATEGY_ID_MAX) {
            return `Strategy ID is ${text.length} characters long; the maximum is ${StrategyUI.STRATEGY_ID_MAX}.`;
        }
        return null;
    }

    /** The builder controls that are not parameter rows (messages for them use these keys). */
    static FIELD_CONTROLS = { _name: 'sbName', _strategy_id: 'sbStrategyId', _structure: 'sbStructure', _signal: 'sbSignalType' };

    /** Session open-bell minute (09:30) and the first / last session minute (09:31 / 15:59). */
    static OPEN_BELL_MIN = 570;
    static SESSION_FIRST_MIN = 571;
    static SESSION_LAST_MIN = 959;

    /**
     * Minute of day of a session clock time, or null: the backend's reader
     * (signals/schedule.py parse_clock_time). HH:MM 24-hour or h:mm AM/PM;
     * a bare number is not a time, seconds must be 00, suffix-less 1-3
     * o'clock is the afternoon, 09:30 counts as 09:31, the session is
     * 09:31-15:59.
     */
    static parseClock(value) {
        if (typeof value !== 'string') return null;
        const m = /^(\d{1,2})(?::(\d{2})(?::(\d{2}))?)?(?:\s*([ap])\.?\s*m?\.?)?$/.exec(value.trim().toLowerCase());
        if (!m) return null;
        let hour = Number(m[1]);
        const minute = Number(m[2] || 0);
        if (m[2] === undefined && m[4] === undefined) return null;
        if (m[3] !== undefined && m[3] !== '00') return null;
        if (minute > 59) return null;
        if (m[4] !== undefined) {
            if (hour < 1 || hour > 12) return null;
            if (m[4] === 'p' && hour !== 12) hour += 12;
            else if (m[4] === 'a' && hour === 12) hour = 0;
        } else if (hour >= 1 && hour <= 3) {
            hour += 12;
        }
        if (hour > 23) return null;
        const total = hour * 60 + minute;
        if (total === StrategyUI.OPEN_BELL_MIN) return StrategyUI.SESSION_FIRST_MIN;
        if (total < StrategyUI.SESSION_FIRST_MIN || total > StrategyUI.SESSION_LAST_MIN) return null;
        return total;
    }

    static formatClock(minute) {
        return `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
    }

    /** /api/signals metadata of a structure ({effect, family, bias, ...}), or null. */
    structureMeta(structure) {
        return ((this.signalCatalog && this.signalCatalog.structures) || []).find(s => s && s.value === structure) || null;
    }

    static CREDIT_STRUCTURES = ['pcs', 'ccs', 'ic', 'short_straddle', 'short_strangle', 'short_butterfly'];
    static FLY_STRUCTURES = ['short_straddle', 'short_butterfly'];

    isCreditStructure(structure) {
        const meta = this.structureMeta(structure);
        if (meta && meta.effect) return meta.effect === 'credit';
        return StrategyUI.CREDIT_STRUCTURES.includes(structure);
    }

    isFlyStructure(structure) {
        const meta = this.structureMeta(structure);
        if (meta && meta.family) return meta.family === 'fly';
        return StrategyUI.FLY_STRUCTURES.includes(structure);
    }

    /**
     * Sides ('PUT' / 'CALL') whose short strike a structure SELLS by delta:
     * where the Min / Max Delta bounds apply (engine_parts.sold_by_delta).
     * Debit spreads and long strangles buy their delta strike; the fly family
     * sells an ATM (or centre-delta) body.
     */
    deltaSoldSides(structure) {
        const legs = StrategyUI.STRUCTURE_LEGS[structure];
        if (!legs || !this.isCreditStructure(structure)) return [];
        return legs.strikes.map(n => (n === 'SHORT_PUT_DELTA' ? 'PUT' : 'CALL'));
    }

    /**
     * Strike rules besides delta (backend engine_parts.strike_rule): the
     * expected move places every short strike a credit structure sells by
     * delta, an OTM % one side's. A side follows Short Strikes at Expected
     * Move % when it is set, else its Short <Side> OTM % when set, else its
     * Short <Side> Delta; two of them on one side are refused.
     */
    static EM_PARAM = 'SHORT_EM_PCT';

    static OTM_PARAMS = { PUT: 'SHORT_PUT_OTM_PCT', CALL: 'SHORT_CALL_OTM_PCT' };

    /** Settings that belong to the expected-move rule (removed with it). */
    static EM_COMPANIONS = ['SHORT_EM_RULE'];

    static isSet(values, name) {
        const x = (values || {})[name];
        return x !== undefined && x !== null && x !== '';
    }

    /** How ``structure`` places its ``side`` ('PUT' / 'CALL') strike: 'em', 'otm' or 'delta'. */
    strikeRuleOf(values, structure, side) {
        if (!this.deltaSoldSides(structure).includes(side)) return 'delta';
        if (StrategyUI.isSet(values, StrategyUI.EM_PARAM)) return 'em';
        if (StrategyUI.isSet(values, StrategyUI.OTM_PARAMS[side])) return 'otm';
        return 'delta';
    }

    /** The setting that places a side's strike by a rule (null when it is chosen by delta). */
    strikeRuleParam(values, structure, side) {
        const rule = this.strikeRuleOf(values, structure, side);
        if (rule === 'em') return StrategyUI.EM_PARAM;
        return rule === 'otm' ? StrategyUI.OTM_PARAMS[side] : null;
    }

    /** The sides a strike-rule setting places for ``structure`` ([] when none). */
    strikeRuleSides(name, structure) {
        const sold = this.deltaSoldSides(structure);
        if (name === StrategyUI.EM_PARAM) return sold;
        const side = Object.keys(StrategyUI.OTM_PARAMS).find(s => StrategyUI.OTM_PARAMS[s] === name);
        return side && sold.includes(side) ? [side] : [];
    }

    /** A side's delta settings: the target and its Min / Max bounds. */
    static sideDeltaParams(side) {
        return [`SHORT_${side}_DELTA`, `SHORT_${side}_DELTA_MIN`, `SHORT_${side}_DELTA_MAX`];
    }

    /**
     * A strike rule now holds a value: the other ways of choosing the same
     * strikes go (the side's delta and its bounds, an OTM % the expected
     * move replaces), so the definition never chooses a strike twice (the
     * backend refuses "two ways to choose the strike"). The removed values are
     * kept for this session, so clearing the rule brings the delta back.
     * Returns the removed names.
     */
    applyStrikeRule(name) {
        const values = this._builderValues || {};
        const structure = this.builderStructure();
        if (!StrategyUI.isSet(values, name)) return [];
        const sides = structure ? this.strikeRuleSides(name, structure)
            : (name === StrategyUI.EM_PARAM ? ['PUT', 'CALL']
                : Object.keys(StrategyUI.OTM_PARAMS).filter(s => StrategyUI.OTM_PARAMS[s] === name));
        const removed = [];
        this._displacedDeltas = this._displacedDeltas || {};
        sides.forEach((side) => {
            const others = StrategyUI.sideDeltaParams(side)
                .concat(name === StrategyUI.EM_PARAM ? [StrategyUI.OTM_PARAMS[side]] : []);
            others.forEach((n) => {
                if (!(n in values)) return;
                if (StrategyUI.isSet(values, n)) this._displacedDeltas[n] = StrategyUI.clone(values[n]);
                delete values[n];
                removed.push(n);
            });
        });
        if (removed.length) {
            const L = n => this.messageLabel(n);
            const what = sides.length === 2 ? 'put and call strikes' : `${sides[0].toLowerCase()} strike`;
            this.addNotice('info', `${L(name)} now places the ${what}, so ${removed.map(L).join(', ')} `
                + `${removed.length === 1 ? 'was' : 'were'} removed: a strike is chosen one way only. `
                + `Empty ${L(name)} (or remove it) to choose by delta again.`, 'strike-rule');
        }
        return removed;
    }

    /**
     * A strike rule was emptied or removed: a side that is now chosen by
     * delta and has no target delta row gets it back (the value the rule
     * replaced in this session, else the catalog default the generator uses
     * when it is absent), so the leg stays visible. Returns the added names.
     */
    releaseStrikeRule(name, { removedAlso = [] } = {}) {
        const values = this._builderValues || {};
        const structure = this.builderStructure();
        const legs = StrategyUI.STRUCTURE_LEGS[structure];
        const defs = this.catalogDefinitions();
        const added = [];
        const sides = !structure ? [] : (name === StrategyUI.EM_PARAM ? this.deltaSoldSides(structure)
            : this.strikeRuleSides(name, structure));
        sides.forEach((side) => {
            const target = `SHORT_${side}_DELTA`;
            if (this.strikeRuleOf(values, structure, side) !== 'delta') return;
            if (!legs || !legs.strikes.includes(target) || target in values || !defs[target]) return;
            const kept = (this._displacedDeltas || {})[target];
            values[target] = kept !== undefined ? StrategyUI.clone(kept) : this.defaultValueFor(target);
            added.push(target);
        });
        if (added.length || removedAlso.length) {
            const L = n => this.messageLabel(n);
            const also = removedAlso.length ? ` ${removedAlso.map(L).join(', ')} went with it.` : '';
            const back = added.length
                ? ` The ${added.map(n => (/PUT/.test(n) ? 'put' : 'call')).join(' and ')} `
                    + `${added.length === 1 ? 'strike is' : 'strikes are'} chosen by delta again (`
                    + `${added.map(n => `${L(n)} = ${this.paramDisplay(n, values[n], values).text}`).join(', ')}).`
                : '';
            this.addNotice('info', `${L(name)} is ${name in values ? 'empty' : 'removed'}.${also}${back}`, 'strike-rule');
        }
        return added;
    }

    /** Follow-ups of a removed row (the × button): a strike rule hands its strikes back to delta. */
    afterParamRemoved(name) {
        const values = this._builderValues || {};
        if (name === StrategyUI.EM_PARAM) {
            const companions = StrategyUI.EM_COMPANIONS.filter(n => n in values);
            companions.forEach((n) => { delete values[n]; });
            this.releaseStrikeRule(name, { removedAlso: companions });
        } else if (Object.values(StrategyUI.OTM_PARAMS).includes(name)) {
            this.releaseStrikeRule(name);
        }
    }

    /** Whether ``name`` is a strike rule (Short Strikes at Expected Move %, Short <Side> OTM %). */
    static isStrikeRule(name) {
        return name === StrategyUI.EM_PARAM || Object.values(StrategyUI.OTM_PARAMS).includes(name);
    }

    /** The structure the builder holds ('' when none is chosen). */
    builderStructure() {
        const sel = document.getElementById('sbStructure');
        return (sel && sel.value) || String((this._builderValues || {}).STRUCTURE || '');
    }

    /** Structure aliases the backend reads (signals/entrymodels.py STRUCTURE_ALIASES). */
    static STRUCTURE_ALIASES = {
        put_credit_spread: 'pcs', call_credit_spread: 'ccs', iron_condor: 'ic', iron_butterfly: 'short_butterfly',
        iron_fly: 'short_butterfly', short_iron_butterfly: 'short_butterfly', short_iron_fly: 'short_butterfly',
        call_debit_spread_put: 'put_debit_spread', call_debit_spread_call: 'call_debit_spread',
        pds: 'put_debit_spread', cds: 'call_debit_spread',
    };

    /** The structure key of a value, any case or alias (backend canonical_structure); null when unknown. */
    canonicalStructure(value) {
        if (typeof value !== 'string') return null;
        let key = value.trim().toLowerCase();
        if (Object.prototype.hasOwnProperty.call(StrategyUI.STRUCTURE_ALIASES, key)) key = StrategyUI.STRUCTURE_ALIASES[key];
        const listed = ((this.signalCatalog && this.signalCatalog.structures) || []).filter(Boolean).map(s => String(s.value));
        return (listed.length ? listed : Object.keys(StrategyUI.STRUCTURE_LEGS)).includes(key) ? key : null;
    }

    /** A switch as the backend's entry reader takes it (signals/entry._Reader.flag); ``fallback`` when unreadable. */
    static backendFlag(value, fallback = false) {
        if (value === null || value === undefined) return fallback;
        if (typeof value === 'boolean') return value;
        if (typeof value === 'string') return ['true', 'yes', '1', 'on'].includes(value.trim().toLowerCase());
        if (typeof value === 'number') return value !== 0;
        return fallback;
    }

    /**
     * The structures the exits manage, the books a definition trades
     * (backend signals.entry.exit_structures): Option Structure, except on
     * orb_dual_side: each enabled side's Lower / Upper Structure (else
     * Option Structure), Option Structure first when a side trades it, and
     * one no side trades left out. [] when none is known.
     */
    exitStructures(values = this._builderValues, structure = this.builderStructure(), modelKey = this._currentModel) {
        const own = structure ? [structure] : [];
        if (modelKey !== 'orb_dual_side') return own;
        const v = values || {};
        const model = this.entryModel(modelKey);
        const defaults = (model && model.defaults) || {};
        const defs = this.catalogDefinitions();
        // The value held, else the model's default (an empty one is not held).
        const read = n => (v[n] !== undefined && v[n] !== null && !(typeof v[n] === 'string' && !v[n].trim())
            ? v[n] : defaults[n]);
        const base = this.canonicalStructure(structure);
        const used = [];
        ['LOWER', 'UPPER'].forEach((side) => {
            const flag = read(`ENABLE_${side}`);
            const on = flag === undefined || flag === null ? (defs[`ENABLE_${side}`] || {}).default : flag;
            if (!StrategyUI.backendFlag(on)) return;
            const raw = read(`${side}_STRUCTURE`);
            const traded = raw === undefined || raw === null ? base : this.canonicalStructure(raw);
            if (traded) used.push(traded);
        });
        if (!used.length) return own;
        return [...new Set((used.includes(base) ? [base] : []).concat(used))];
    }

    /**
     * The book of the structures the exits manage (exitStructures):
     * {structures, structure: the first (the one messages name), effect:
     * 'credit' / 'debit', null when unknown or when they mix both}.
     */
    exitBook(structures) {
        const list = (Array.isArray(structures) ? structures : [structures]).filter(Boolean);
        const effects = [...new Set(list.map(s => this.structureEffect(s)))];
        return { structures: list, structure: list[0] || null, effect: effects.length === 1 ? effects[0] : null };
    }

    /**
     * Whether the "add parameter" menu leaves a parameter out for these
     * values: deprecated names (a stored one is shown read-only), the internal
     * exit toggles, a strike delta (or its bounds) of a side the structure
     * does not trade, a centre delta outside the fly family, event days
     * without their Avoid switch, and the cooldown with one entry a day.
     */
    hiddenFromAddMenu(name, values, structure) {
        return this.addMenuExclusion(name, values, structure) !== null;
    }

    /** Wing sides each structure builds (backend signals/entrymodels.py STRUCTURES wing_sides). */
    static WING_SIDES = {
        pcs: ['PUT'], ccs: ['CALL'], put_debit_spread: ['PUT'], call_debit_spread: ['CALL'],
        ic: ['PUT', 'CALL'], short_strangle: ['PUT', 'CALL'], short_straddle: ['PUT', 'CALL'],
        short_butterfly: ['PUT', 'CALL'], long_straddle: [], long_strangle: [],
    };

    /** Wing-sizing parameters (backend engine_parts.WING_PARAMS and their methods). */
    static WING_SIZE_PARAMS = ['LONG_PUT_METHOD', 'LONG_PUT_VALUE', 'LONG_PUT_DELTA', 'LONG_CALL_METHOD',
        'LONG_CALL_VALUE', 'LONG_CALL_DELTA', 'SPREAD_WIDTH', 'SPREAD_WIDTH_PCT', 'MAX_SPREAD_WIDTH', 'WING_WIDTH',
        'STRANGLE_LONG_METHOD', 'STRANGLE_LONG_VALUE'];

    /**
     * Why the add-parameter menu does not offer ``name`` (null when it does):
     * 'catalog' (deprecated, or an exit-method internal), 'platform' (not
     * available on the 0dtespx platform or not used by the generator: catalog
     * support unsupported / informational), 'model' (a setting of another
     * entry model), 'structure' (a leg or wing the structure does not have),
     * 'context' (needs another setting first). A stored value is always shown.
     */
    addMenuExclusion(name, values, structure) {
        const def = this.catalogDefinitions()[name] || {};
        if (def.deprecated) return 'catalog';
        if (StrategyUI.EXIT_METHOD_INTERNAL.includes(name)) return 'catalog';
        if (def.support === 'unsupported' || def.support === 'informational') return 'platform';
        const models = this.entryModels();
        const model = this.entryModel(this._currentModel || (document.getElementById('sbSignalType') || {}).value);
        if (model && models.some(m => (m.params || []).includes(name)) && !(model.params || []).includes(name)) {
            return 'model';
        }
        if (structure) {
            const wings = StrategyUI.WING_SIDES[structure];
            const side = /^LONG_(PUT|CALL)_/.exec(name);
            if (wings && side && !wings.includes(side[1])) return 'structure';
            if (wings && !wings.length && StrategyUI.WING_SIZE_PARAMS.includes(name)) return 'structure';
            // A strike rule places a short strike a credit structure sells (an OTM % one side's).
            if (StrategyUI.isStrikeRule(name) && !this.strikeRuleSides(name, structure).length) return 'structure';
            if (StrategyUI.EM_COMPANIONS.includes(name) && !this.deltaSoldSides(structure).length) return 'structure';
        }
        return this.contextExclusion(name, values, structure) ? 'context' : null;
    }

    /** The menu's older per-setting rules (one centre delta, event days with their switch, ...). */
    contextExclusion(name, values, structure) {
        if (structure) {
            const legs = StrategyUI.STRUCTURE_LEGS[structure];
            if (legs && /^SHORT_(PUT|CALL)_DELTA$/.test(name) && !legs.strikes.includes(name)) return true;
            const bound = /^SHORT_(PUT|CALL)_DELTA_(MIN|MAX)$/.exec(name);
            if (bound && legs && !this.deltaSoldSides(structure).includes(bound[1])) return true;
            if (/^CENTER_(CALL|PUT)_DELTA$/.test(name) && !this.isFlyStructure(structure)) return true;
            // A side a strike rule places takes no delta (nor delta bounds): both would be refused.
            const sideDelta = /^SHORT_(PUT|CALL)_DELTA(?:_MIN|_MAX)?$/.exec(name);
            if (sideDelta && this.strikeRuleOf(values, structure, sideDelta[1]) !== 'delta') return true;
        }
        // The expected move places every sold strike: no OTM % next to it; its rule needs it.
        if (Object.values(StrategyUI.OTM_PARAMS).includes(name) && StrategyUI.isSet(values, StrategyUI.EM_PARAM)) return true;
        if (StrategyUI.EM_COMPANIONS.includes(name) && !(StrategyUI.EM_PARAM in values)) return true;
        const center = /^CENTER_(CALL|PUT)_DELTA$/.exec(name);
        if (center) {
            const other = center[1] === 'CALL' ? 'CENTER_PUT_DELTA' : 'CENTER_CALL_DELTA';
            if (values[other] !== undefined && values[other] !== null) return true;
        }
        const days = /^(FOMC|CPI|NFP)_DAYS_(BEFORE|AFTER)$/.exec(name);
        if (days && !StrategyUI.isTruthy(values[`AVOID_${days[1]}`])) return true;
        if (name === 'MINUTES_BETWEEN_POSITIONS' && !(Number(values.MAX_DAILY_TRADES) > 1)) return true;
        return false;
    }

    /**
     * Live checks of the builder values, mirroring what the backend refuses
     * (level 'error': Save is blocked) or reports as having no effect
     * ('warn'). Each names the fields it is about: [{level, fields, text}].
     */
    builderChecks(values = this._builderValues, structure = this.builderStructure(), modelKey = this._currentModel) {
        const v = values || {};
        const defs = this.catalogDefinitions();
        const out = [];
        const add = (level, fields, text) => out.push({ level, fields, text, source: 'client' });
        const has = n => v[n] !== undefined && v[n] !== null && v[n] !== '';
        const num = (n) => {
            if (!has(n) || typeof v[n] === 'boolean') return null;
            const x = Number(v[n]);
            return Number.isFinite(x) ? x : null;
        };
        // Running text names a field without its unit note ("Short Put Delta", not "... (fraction)").
        const L = n => this.messageLabel(n);
        const sLabel = structure ? this.structureLabel(structure) : '';
        const set = x => x !== null && x !== undefined;

        // Catalog range of every number (the backend's "has an invalid value").
        Object.keys(v).forEach((n) => {
            const d = defs[n];
            if (!d || (d.param_type || 'number') !== 'number' || num(n) === null) return;
            const x = num(n);
            const lo = d.min_value;
            const hi = d.max_value;
            if ((set(lo) && x < lo) || (set(hi) && x > hi)) {
                const range = set(lo) && set(hi) ? `from ${lo} to ${hi}` : (set(lo) ? `at least ${lo}` : `at most ${hi}`);
                add('error', [n], `${L(n)} must be ${range}; ${x} is outside the allowed range.`);
            }
        });

        // Signed percent move bands: Min above Max lets nothing through.
        [['MOVE_FROM_OPEN_MIN', 'MOVE_FROM_OPEN_MAX'], ['MOVE_FROM_PRIOR_CLOSE_MIN', 'MOVE_FROM_PRIOR_CLOSE_MAX']]
            .forEach(([lo, hi]) => {
                const a = num(lo);
                const b = num(hi);
                if (a !== null && b !== null && a > b + 1e-12) {
                    add('error', [lo, hi], `${L(lo)} ${a} is above ${L(hi)} ${b}: no move can pass.`);
                }
            });
        this.legacyMoveConflicts(v).forEach(c => add('error', c.fields, c.text));

        // VIX band: 0 is no floor, 100 (or more) no cap. An absent bound of a
        // model that fills it (iv: VIX_MIN 15 / VIX_MAX 35, gate_defaults) is
        // that default, so VIX_MIN 40 alone is refused against the cap of 35.
        if (has('VIX_MIN') || has('VIX_MAX')) {
            const model = modelKey ? this.entryModel(modelKey) : null;
            const fill = (n) => {
                if (has(n)) return { x: num(n), shown: true };
                const gd = model && Array.isArray(model.gate_defaults) ? model.gate_defaults : [];
                const d = model && model.defaults ? model.defaults[n] : undefined;
                return gd.includes(n) && d !== undefined && d !== null && Number.isFinite(Number(d))
                    ? { x: Number(d), shown: false } : { x: null, shown: false };
            };
            const lo = fill('VIX_MIN');
            const hi = fill('VIX_MAX');
            if (lo.x !== null && hi.x !== null && lo.x > 0 && hi.x < 100 && lo.x >= hi.x) {
                const say = (n, b) => (b.shown ? `${L(n)} ${b.x}`
                    : `${L(n)} ${b.x} (the ${this.entryModelLabel(modelKey)} default, which applies while its row is absent)`);
                add('error', ['VIX_MIN', 'VIX_MAX'].filter(has), `${say('VIX_MIN', lo)} must be below ${say('VIX_MAX', hi)}: `
                    + 'no VIX level is inside the band. Lower the minimum, raise the maximum'
                    + (lo.shown && hi.shown ? '.' : ', or add the missing bound (0 = no floor, 100 = no cap).'));
            }
        }
        // Premium band: 0 / empty is off.
        const pmin = num('PREMIUM_MIN');
        const pmax = num('PREMIUM_MAX');
        if (pmin && pmax && pmin >= pmax) {
            add('error', ['PREMIUM_MIN', 'PREMIUM_MAX'], `${L('PREMIUM_MIN')} ${pmin} must be below ${L('PREMIUM_MAX')} `
                + `${pmax}: no premium is inside the band.`);
        }
        // A moving-average or RSI filter switched on gates nothing with its mode at None.
        Object.entries(StrategyUI.FILTER_MODE_PARAMS).forEach(([flag, mode]) => {
            if (!has(flag) || !StrategyUI.isTruthy(v[flag]) || !defs[mode]) return;
            const model = modelKey ? this.entryModel(modelKey) : null;
            const modelMode = model && model.defaults && !has(mode) ? model.defaults[mode] : undefined;
            const value = has(mode) ? v[mode] : (modelMode !== undefined ? modelMode : defs[mode].default);
            if (value !== undefined && value !== null && String(value).trim() !== '' && String(value).trim().toUpperCase() !== 'NONE') return;
            add('warn', [has(mode) ? mode : flag], `${L(flag)} is on but ${L(mode)} is None: the filter checks nothing. `
                + `Choose a price mode in ${L(mode)}${has(mode) ? '' : ' (add it)'}, or turn ${L(flag)} off.`);
        });
        // Daily RSI filter (backend entry._analyse_daily_rsi): its period turns
        // it on and needs a relationship and a level; without a period the
        // other two do nothing.
        if (defs.DAILY_RSI_PERIOD) {
            const P = 'DAILY_RSI_PERIOD';
            const LV = 'DAILY_RSI_LEVEL';
            const M = 'DAILY_RSI_MODE';
            if (has(P)) {
                if (!has(M)) {
                    add('error', [P], `${L(P)} ${v[P]} needs ${L(M)}: Above (enter while the daily RSI is at or above `
                        + `${L(LV)}) or Below (at or below it). Add it with + Add Entry parameter.`);
                }
                if (!has(LV)) {
                    add('error', [P], `${L(P)} ${v[P]} needs ${L(LV)}: the RSI level from 0 to 100 that ${L(M)} compares `
                        + 'with (typically 30, 50 or 70). Add it with + Add Entry parameter.');
                }
                const level = num(LV);
                const mode = has(M) ? String(v[M]).trim().toUpperCase() : null;
                if (level !== null && level >= 0 && level <= 100 && (mode === 'ABOVE' || mode === 'BELOW')) {
                    const above = mode === 'ABOVE';
                    const word = StrategyUI.humanizeEnum(mode);
                    if ((above && level <= 0) || (!above && level >= 100)) {
                        add('warn', [LV], `${L(LV)} ${level} has no effect with ${L(M)} ${word}: the daily RSI is never `
                            + `${above ? 'below' : 'above'} ${level}, so every session passes. Empty ${L(P)} turns the `
                            + 'filter off.');
                    } else if ((above && level >= 100) || (!above && level <= 0)) {
                        add('error', [LV, M], `${L(LV)} ${level} with ${L(M)} ${word} can never pass: the daily RSI `
                            + `reaches ${level} only while no close in its averages has ${above ? 'fallen' : 'risen'}. `
                            + `Choose a level between 0 and 100.`);
                    }
                }
            } else {
                const idle = [LV, M].filter(has);
                if (idle.length) {
                    add('warn', idle, `${idle.map(L).join(' / ')} ${idle.length === 1 ? 'has' : 'have'} no effect without `
                        + `${L(P)} (the daily RSI filter is off).`);
                }
            }
        }

        // Short strike delta bounds (only on a side a credit structure sells by delta).
        if (structure) {
            const sold = this.deltaSoldSides(structure);
            ['PUT', 'CALL'].forEach((side) => {
                const lo = `SHORT_${side}_DELTA_MIN`;
                const hi = `SHORT_${side}_DELTA_MAX`;
                const t = `SHORT_${side}_DELTA`;
                const written = [lo, hi].filter(has);
                if (!written.length) return;
                if (!sold.includes(side)) {
                    add('warn', written, `${written.map(L).join(' / ')} ${written.length === 1 ? 'has' : 'have'} no `
                        + `effect: ${sLabel} sells no ${side.toLowerCase()} strike by delta (the bounds apply to the `
                        + `short strike a credit structure selects with ${L(t)}).`);
                    return;
                }
                const rule = this.strikeRuleParam(v, structure, side);
                if (rule) {
                    add('warn', written, `${written.map(L).join(' / ')} ${written.length === 1 ? 'has' : 'have'} no `
                        + `effect: the ${side.toLowerCase()} strike is placed by ${L(rule)}, not by delta.`);
                    return;
                }
                const a = num(lo);
                const b = num(hi);
                const tdef = defs[t] || {};
                const target = num(t) !== null ? num(t) : (set(tdef.default) ? Number(tdef.default) : 0.2);
                const dflt = has(t) ? '' : ', the catalog default';
                if (a !== null && b !== null && a > b + 1e-12) {
                    add('error', [lo, hi], `${L(lo)} ${a} is above ${L(hi)} ${b}: no strike can be inside the bounds.`);
                    return;
                }
                if (a !== null && a > target + 1e-12) {
                    add('error', [lo, t], `${L(lo)} ${a} is above the target ${L(t)} (${target}${dflt}): the bounds `
                        + 'must contain the target (min \u2264 target \u2264 max).');
                }
                if (b !== null && b < target - 1e-12) {
                    add('error', [hi, t], `${L(hi)} ${b} is below the target ${L(t)} (${target}${dflt}): the bounds `
                        + 'must contain the target (min \u2264 target \u2264 max).');
                }
            });
            // Strike rules (backend engine_parts._rule_report): only for the
            // short strikes a credit structure sells, one way per side.
            const EM = StrategyUI.EM_PARAM;
            const OTM = StrategyUI.OTM_PARAMS;
            const rules = [EM, ...Object.values(OTM)].filter(has);
            if (rules.length && !sold.length) {
                rules.forEach(n => add('error', [n], `${L(n)} places a sold strike, but ${sLabel} sells none chosen `
                    + 'that way (it is for put and call credit spreads, iron condors and short strangles; a debit '
                    + 'spread buys its strike, a fly or straddle sells the at-the-money body).'));
            } else if (rules.length) {
                sold.forEach((side) => {
                    const ways = [EM, OTM[side], `SHORT_${side}_DELTA`].filter(has);
                    if (ways.length > 1) {
                        add('error', ways, `${ways.map(L).join(' and ')} choose the ${side.toLowerCase()} strike in `
                            + 'two ways: set only one of them.');
                    }
                });
                Object.entries(OTM).forEach(([side, n]) => {
                    if (has(n) && !sold.includes(side)) {
                        add('warn', [n], `${L(n)} has no effect: ${sLabel} sells no ${side.toLowerCase()} strike.`);
                    }
                });
                // A heads-up (the backend accepts it): both sides sold, an OTM %
                // on one only and no delta on the other, which then takes the
                // catalog default delta.
                if (sold.length === 2) {
                    const ruled = sold.filter(s => this.strikeRuleOf(v, structure, s) === 'otm');
                    const byDelta = sold.filter(s => this.strikeRuleOf(v, structure, s) === 'delta');
                    const target = byDelta.length ? `SHORT_${byDelta[0]}_DELTA` : null;
                    if (ruled.length === 1 && byDelta.length === 1 && !has(target)) {
                        const r = ruled[0].toLowerCase();
                        const o = byDelta[0].toLowerCase();
                        const tdef = defs[target] || {};
                        const d = set(tdef.default) ? tdef.default : 0.2;
                        add('warn', [OTM[ruled[0]]], `Only the ${r} strike is placed by ${L(OTM[ruled[0]])}: the ${o} `
                            + `strike is chosen by delta, and with ${L(target)} not set it takes the catalog default `
                            + `${d}. Add ${L(OTM[byDelta[0]])} to place the ${o} strike the same way, or ${L(target)} `
                            + 'to choose its delta.');
                    }
                }
            }
            if (has('SHORT_EM_RULE') && !has(EM) && String(v.SHORT_EM_RULE).trim().toUpperCase() !== 'STRIKES') {
                add('warn', ['SHORT_EM_RULE'], `${L('SHORT_EM_RULE')} has no effect without ${L(EM)} (the short `
                    + 'strikes are chosen by delta).');
            }
            // A strike delta of a side the structure does not trade is never used.
            const legs = StrategyUI.STRUCTURE_LEGS[structure];
            if (legs) {
                ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'].filter(n => has(n) && !legs.strikes.includes(n)).forEach((n) => {
                    add('warn', [n], `${L(n)} has no effect: ${sLabel} `
                        + (legs.strikes.length
                            ? `chooses only its ${legs.strikes.map(L).join(' / ')} strike by delta.`
                            : 'chooses no strike by delta (its body is at the money). Remove it.'));
                });
            }
        }

        // Fly centre delta: one side only, and only on a fly-family structure.
        const centers = ['CENTER_CALL_DELTA', 'CENTER_PUT_DELTA'].filter(has);
        if (centers.length === 2) {
            add('error', centers, `${L(centers[0])} and ${L(centers[1])} are both set: WhisperTrades centres the `
                + 'body on one target delta (call or put); set only one.');
        } else if (centers.length && structure && !this.isFlyStructure(structure)) {
            add('warn', centers, `${L(centers[0])} has no effect: ${sLabel} has no sold body (the centre delta `
                + 'places the body of a short butterfly / short straddle).');
        }

        // Clock times: the session reader, the exit time and the stop window.
        const minutes = {};
        ['ENTRY_TIME_START', 'ENTRY_TIME_END', 'EXIT_TIME', 'EARLIEST_STOP_TIME', 'LATEST_STOP_TIME'].forEach((n) => {
            if (!has(n)) return;
            const m = StrategyUI.parseClock(String(v[n]));
            const span = n === 'EXIT_TIME' ? '09:32 and 15:59' : '09:31 and 15:59';
            if (m === null) {
                add('error', [n], `${L(n)} "${v[n]}" is not a session time: use HH:MM (24-hour) or h:mm AM/PM `
                    + `between ${span} ET.`);
                return;
            }
            if (n === 'EXIT_TIME' && m <= StrategyUI.SESSION_FIRST_MIN) {
                add('error', [n], `${L(n)} ${StrategyUI.formatClock(m)} is the first session minute: every position `
                    + 'would be closed as it opens. Use 09:32-15:59, or leave it empty for no clock-time exit.');
                return;
            }
            minutes[n] = m;
        });
        const clock = StrategyUI.formatClock;
        if (set(minutes.EARLIEST_STOP_TIME) && set(minutes.LATEST_STOP_TIME)
            && minutes.EARLIEST_STOP_TIME > minutes.LATEST_STOP_TIME) {
            add('error', ['EARLIEST_STOP_TIME', 'LATEST_STOP_TIME'], `${L('EARLIEST_STOP_TIME')} `
                + `${clock(minutes.EARLIEST_STOP_TIME)} is after ${L('LATEST_STOP_TIME')} ${clock(minutes.LATEST_STOP_TIME)}: `
                + 'the monitored stops could never be checked. Swap them, or leave one empty.');
        }
        const { ENTRY_TIME_START: start, ENTRY_TIME_END: end, EXIT_TIME: exitAt } = minutes;
        if (set(exitAt) && set(start) && set(end) && start < end) {
            if (start >= exitAt) {
                add('error', ['ENTRY_TIME_START', 'EXIT_TIME'], `${L('ENTRY_TIME_START')} ${clock(start)} is at or after `
                    + `${L('EXIT_TIME')} ${clock(exitAt)}: every position would be closed as it opens. Start the entry `
                    + 'window earlier or move the exit time later.');
            } else if (end > exitAt) {
                add('warn', ['ENTRY_TIME_END'], `${L('ENTRY_TIME_END')} ${clock(end)} has no effect after `
                    + `${L('EXIT_TIME')} ${clock(exitAt)}: entries stop at ${clock(exitAt)}.`);
            }
        }

        // The exits are judged by the structures they manage (backend
        // param_catalog._exit_report): Option Structure, on a dual-range ORB
        // the structures its sides trade.
        const traded = this.exitStructures(v, structure, modelKey);

        // A credit position keeps at most its whole credit.
        const credit = traded.find(s => this.structureEffect(s) === 'credit');
        if (credit) {
            const pt = num('PROFIT_TARGET_PCT');
            if (pt !== null && pt > 100) {
                add('error', ['PROFIT_TARGET_PCT'], `${L('PROFIT_TARGET_PCT')} ${pt} is impossible on `
                    + `${this.structureLabel(credit)}, a credit structure: the most a credit position can keep is 100% `
                    + 'of the credit (closing for $0). Use 100 or less (50 = buy back at half the credit).');
            }
        }

        // Graduated schedules, read and judged as the backend does
        // (engine_parts._schedule / _graduated_*_problems) and worded as it
        // words them, so the two never disagree: shown with userWarning.
        const graduated = { graduated_tp: 'GRADUATED_TP', graduated_sl: 'GRADUATED_SL' }[this.strategyExitMethod(v)];
        if (graduated) {
            const report = this.graduatedReport(graduated, v, traded);
            if (report.empty) {
                // No schedule: the method's "needs" refusal. ``quiet``: a new row starts
                // empty (its placeholder shows an example), so it is shown once the
                // schedule was edited or removed, or after a Save attempt
                // (renderFieldMessages / saveChecks); under Exit Method when the row is gone.
                const field = Object.prototype.hasOwnProperty.call(v, graduated) ? graduated : 'EXIT_METHOD';
                out.push({ level: 'error', fields: [field], text: report.errors[0], source: 'client',
                    quiet: [graduated] });
            } else {
                report.errors.forEach(t => add('error', [graduated], t));
                report.warnings.forEach(w => add('warn', w.fields, w.text));
            }
        }

        // Event blackouts: the window needs its switch; two forms of one blackout are refused.
        ['FOMC', 'CPI', 'NFP'].forEach((e) => {
            const on = StrategyUI.isTruthy(v[`AVOID_${e}`]);
            const days = [`${e}_DAYS_BEFORE`, `${e}_DAYS_AFTER`].filter(n => num(n) !== null && num(n) !== 0);
            const symmetric = num(`${e}_AVOIDANCE_DAYS`);
            if (on && symmetric) {
                add('error', [`AVOID_${e}`, `${e}_AVOIDANCE_DAYS`], `${L(`AVOID_${e}`)} and `
                    + `${L(`${e}_AVOIDANCE_DAYS`)} ${symmetric} are two ${e} blackouts: set the window with `
                    + `${L(`${e}_DAYS_BEFORE`)} / ${L(`${e}_DAYS_AFTER`)}, or use ${L(`${e}_AVOIDANCE_DAYS`)} alone.`);
            }
            if (!on && days.length) {
                add('warn', days, `${days.map(L).join(' / ')} ${days.length === 1 ? 'has' : 'have'} no effect without `
                    + `${L(`AVOID_${e}`)} on (the ${e} blackout switch).`);
            }
        });

        // Trail sensitivity needs a trail.
        if (has('TRAIL_SENSITIVITY')) {
            const method = String(v.EXIT_METHOD || (this.isLegacyTrailing(v) ? 'trailing_profit' : 'standard')).toLowerCase();
            if (!['trailing_profit', 'trailing_stop'].includes(method) || num('TRAIL_PCT') === null) {
                const short = StrategyUI.exitMethodShortLabel;
                add('warn', ['TRAIL_SENSITIVITY'], `${L('TRAIL_SENSITIVITY')} has no effect: no trail is active `
                    + `(${L('EXIT_METHOD')} "${short('trailing_profit')}" or "${short('trailing_stop')}", with `
                    + `${L('TRAIL_PCT')} set).`);
            }
        }

        // Filters that read bundled market data need their companion setting.
        if (has('DAILY_SMA_DAYS') && !has('DAILY_SMA_MODE') && defs.DAILY_SMA_MODE) {
            add('error', ['DAILY_SMA_DAYS'], `${L('DAILY_SMA_DAYS')} needs ${L('DAILY_SMA_MODE')} (add it): `
                + `${(defs.DAILY_SMA_MODE.options || []).map(o => this.optionLabel('DAILY_SMA_MODE', o)).join(' or ')}.`);
        }
        const cross = ['EMA_CROSS_FAST', 'EMA_CROSS_SLOW'].filter(n => defs[n]);
        if (cross.length === 2 && cross.filter(has).length === 1) {
            const given = cross.find(has);
            const missing = cross.find(n => !has(n));
            add('error', [given], `The EMA crossover needs both periods: ${L(given)} is set, ${L(missing)} is not (add it).`);
        }
        // The cooldown only spaces a second entry of the day.
        if (has('MINUTES_BETWEEN_POSITIONS') && !(num('MAX_DAILY_TRADES') > 1)) {
            add('warn', ['MINUTES_BETWEEN_POSITIONS'], `${L('MINUTES_BETWEEN_POSITIONS')} has no `
                + `effect with ${L('MAX_DAILY_TRADES')} ${num('MAX_DAILY_TRADES') ?? 1}: it only spaces a later entry of the day.`);
        }
        return out;
    }

    // ---- Graduated exits (GRADUATED_TP / GRADUATED_SL) ----------------------
    //
    // A schedule "(m1,v1),(m2,v2),..." counts minutes from the entry fill.
    // Step i is in force from the previous step's minute (the fill, for the
    // first) through its own minute: (30,50) = from the fill through minute
    // 30. After the last step the graduated rule ends. Take-profit steps are
    // positive (a credit structure keeps at most 100% of its credit, a debit
    // one may gain more), stop steps negative (a debit structure loses at
    // most 100%). The backend (engine_parts, main) is the authority; these
    // mirror its reading and its words.

    /** Minutes of a full regular session (backend engine_parts.SESSION_MINUTES). */
    static SESSION_MINUTES = 390;

    /** One "(minutes, %)" step of the text form, ASCII digits (backend engine_parts._STEP_TEXT). */
    static STEP_TEXT = '\\(\\s*(-?[0-9]+(?:\\.[0-9]+)?)\\s*,\\s*(-?[0-9]+(?:\\.[0-9]+)?)\\s*\\)';

    /**
     * Placeholder schedules per field and book (the hint explains the first
     * step): the examples of the messages under the field
     * (scheduleExample), and with no structure chosen one legal on both books.
     */
    static GRADUATED_EXAMPLES = {
        GRADUATED_TP: { credit: '(30,50),(60,25)', debit: '(30,50),(60,25)', neutral: '(30,50),(60,25)' },
        GRADUATED_SL: { credit: '(30,-200),(60,-100)', debit: '(30,-50),(60,-30)', neutral: '(30,-50),(60,-30)' },
    };

    /**
     * The example schedule of a message, legal on every structure of its book
     * (backend engine_parts.schedule_example): take profit (30,50),(60,25);
     * stop loss (30,-200),(60,-100), on a debit structure (30,-50),(60,-30).
     */
    static scheduleExample(loss, debit = false) {
        if (!loss) return '(30,50),(60,25)';
        return debit ? '(30,-50),(60,-30)' : '(30,-200),(60,-100)';
    }

    /**
     * ``value`` with the method's sign when that is a legal step on the book,
     * else a typical step (backend engine_parts._example_value): a debit stop
     * is never below -100 (-50 instead), a credit target never above 100.
     */
    static scheduleExampleValue(value, loss, debit) {
        const v = loss ? -Math.abs(value) : Math.abs(value);
        if (v === 0 || (loss && debit && v < -100) || (!loss && !debit && v > 100)) return loss ? -50 : 50;
        return v;
    }

    /** The catalog's refusal of a schedule that is not a list of numeric pairs (backend main._schedule_shape_problem). */
    static scheduleShapeProblem(name, debit) {
        return `'${name}' must be a list of (minutes, %) pairs, e.g. "`
            + `${StrategyUI.scheduleExample(name === 'GRADUATED_SL', debit)}".`;
    }

    /** A number as Python's "%g" writes it, for the backend's wording: 30, 30.5, -150, 1.05, 1e+06, inf. */
    static pyG(x) {
        const n = Number(x);
        if (Number.isNaN(n)) return 'nan';
        if (!Number.isFinite(n)) return n > 0 ? 'inf' : '-inf';
        if (n === 0) return Object.is(n, -0) ? '-0' : '0';
        const trim = s => (s.includes('.') ? s.replace(/0+$/, '').replace(/\.$/, '') : s);
        const [mantissa, exp] = n.toExponential(5).split('e');
        const e = Number(exp);
        if (e < -4 || e >= 6) return `${trim(mantissa)}e${e < 0 ? '-' : '+'}${String(Math.abs(e)).padStart(2, '0')}`;
        return trim(n.toFixed(5 - e));
    }

    /**
     * A schedule number as the backend stores it before any check
     * (param_catalog._schedule_number): whole numbers exact (-0 is 0), other
     * numbers to 10 decimals.
     */
    static scheduleNumber(x) {
        if (Number.isInteger(x) && Math.abs(x) < 1e15) return x === 0 ? 0 : x;
        return Number(x.toFixed(10));
    }

    /** A [minutes, %] step as the user writes it: "(30,50)". */
    static scheduleStep(step) {
        return `(${StrategyUI.pyG(step[0])},${StrategyUI.pyG(step[1])})`;
    }

    /** Python's float() of a step element: a number, or numeric text; null when it has none. */
    static pyFloat(x) {
        if (typeof x === 'number') return x;
        if (typeof x !== 'string') return null;
        const t = x.trim();
        const digits = '[0-9](?:_?[0-9])*';
        if (new RegExp(`^[+-]?(?:${digits}(?:\\.(?:${digits})?)?|\\.${digits})(?:e[+-]?${digits})?$`, 'i').test(t)) {
            return Number(t.replace(/_/g, ''));
        }
        return /^[+-]?(inf|infinity|nan)$/i.test(t) ? NaN : null;
    }

    /** A value as Python's %r shows it in the backend's messages: [60], [True, 50], [30, inf]. */
    static pyRepr(x) {
        if (Array.isArray(x)) return `[${x.map(StrategyUI.pyRepr).join(', ')}]`;
        if (x === true) return 'True';
        if (x === false) return 'False';
        if (x === null || x === undefined) return 'None';
        if (typeof x === 'string') return `'${x}'`;
        if (typeof x === 'number' && !Number.isFinite(x)) return StrategyUI.pyG(x);
        return typeof x === 'object' ? JSON.stringify(x) : String(x);
    }

    /**
     * The sentence that translates a schedule written the old way (each step
     * in force FROM its minute on, the last one to the close; ``before`` the
     * Stop Loss % in force before the first step, 0 = none) into today's
     * form; '' when none applies (backend engine_parts._old_meaning). Only an
     * all-positive schedule gets one: the old code accepted nothing else.
     * Today's form differs only at each step's own minute, so it is not
     * called "the same"; its last step lasts to the close, so a Stop Loss %
     * in force (``before``) can go.
     */
    static scheduleOldMeaning(pairs, loss, debit, structure, before = 0) {
        if (!pairs.length || pairs.some(s => s[1] <= 0)) return '';
        const S = StrategyUI.SESSION_MINUTES;
        const G = StrategyUI.pyG;
        const sign = loss ? -1 : 1;
        let head = 'Written with each step in force from its minute on';
        if (before > 0 && pairs[0][0] > 0) head += ` and STOP_LOSS_PCT=${G(before)} before the first`;
        head += ' (the old meaning)? ';
        // [start, end, %] windows of the old reading, cut at the close
        const ends = pairs.slice(1).map(s => s[0]).concat([S]);
        const windows = (before > 0 ? [[0, pairs[0][0], before]] : []).concat(pairs.map((s, i) => [s[0], ends[i], s[1]]))
            .filter(w => w[0] < S).map(w => [w[0], Math.min(w[1], S), w[2]]).filter(w => w[1] > w[0]);
        if (!windows.length) return '';
        if (loss && debit && windows.some(w => w[2] > 100)) {
            return `${head}Its steps above 100 never triggered on ${structure}, a debit structure (a bought position `
                + 'loses at most 100% of the debit paid), so no schedule today is the same';
        }
        if (!loss && !debit && structure && windows.some(w => w[2] > 100)) return '';
        const now = windows.map(w => StrategyUI.scheduleStep([w[1], sign * w[2]])).join(',');
        if (loss && before <= 0 && pairs[0][0] > 0) {
            return `${head}The closest is now ${now}: today the first step applies from the fill (the old schedule `
                + `had no % stop before minute ${G(pairs[0][0])})`;
        }
        return `${head}In today's form that is ${now}`
            + (loss && before > 0 ? ', and STOP_LOSS_PCT can then be removed (the last step lasts to the close)' : '');
    }

    /**
     * Read a graduated schedule as the backend does (param_catalog's
     * canonical numbers, then engine_parts._schedule): {steps, error,
     * unread, quoted}. ``steps`` are [minutes, %] pairs sorted by minute
     * (each % keeps its sign); ``error`` is the backend's wording after the
     * field name ("has two steps at minute 30: ..."); ``unread`` is a list
     * form JSON cannot read (a Python literal), left to the backend;
     * ``quoted`` a list with numbers written as text, which the catalog
     * refuses (scheduleShapeProblem). Empty ("", "[]") is no schedule.
     * ``loss`` (GRADUATED_SL) and ``debit`` (the structure's book) choose the
     * example of a message; ``structure`` (null when unknown) is named by the
     * old-meaning translation of a minute-0 schedule.
     */
    static parseSchedule(value, loss = false, debit = false, structure = null) {
        const G = StrategyUI.pyG;
        const example = StrategyUI.scheduleExample(loss, debit);
        const result = (steps, error, extra = {}) => Object.assign({ steps, error, unread: false, quoted: false }, extra);
        const fail = error => result([], error);
        const shape = fail(`is not a list of (minutes, %) pairs, e.g. "${example}"`);
        if (value === null || value === undefined) return result([], null);
        let raw = value;
        if (typeof raw === 'string') {
            const text = raw.trim();
            if (!text || text === '[]' || text === '{}') return result([], null);
            if (text.startsWith('[')) {
                // Python's literal_eval reads no true / false / null.
                if (/\b(true|false|null)\b/.test(text)) return shape;
                try {
                    raw = JSON.parse(text.replace(/\(/g, '[').replace(/\)/g, ']'));
                } catch (error) {
                    return result([], null, { unread: true });
                }
            } else {
                const re = new RegExp(StrategyUI.STEP_TEXT, 'g');
                const found = [...text.matchAll(re)];
                if (!found.length || text.replace(re, '').replace(/,/g, '').trim()) return shape;
                raw = found.map(m => [Number(m[1]), Number(m[2])]);
            }
        }
        if (!Array.isArray(raw)) return shape;
        // The backend stores a list of finite numeric pairs in its canonical text
        // first (sorted by minute, whole numbers exact, others to 10 decimals);
        // any other list is read as given.
        if (raw.every(p => Array.isArray(p) && p.length === 2 && p.every(x => typeof x === 'number' && Number.isFinite(x)))) {
            raw = [...raw].sort((a, b) => a[0] - b[0]).map(p => p.map(StrategyUI.scheduleNumber));
        }
        const pairs = [];
        let quoted = false;
        for (const pair of raw) {
            if (!Array.isArray(pair) || pair.length !== 2) {
                return fail(`has a step that is not a (minutes, %) pair: ${StrategyUI.pyRepr(pair)}. Write each step as `
                    + `(minutes, %), e.g. "${example}"`);
            }
            const minutes = typeof pair[0] === 'boolean' ? null : StrategyUI.pyFloat(pair[0]);
            const pct = typeof pair[1] === 'boolean' ? null : StrategyUI.pyFloat(pair[1]);
            if (minutes === null || pct === null || !Number.isFinite(minutes) || !Number.isFinite(pct)) {
                return fail(`has a non-numeric step ${StrategyUI.pyRepr(pair)}`);
            }
            if (typeof pair[0] === 'string' || typeof pair[1] === 'string') quoted = true;
            if (minutes < 0) {
                return fail(`step (${G(minutes)},${G(pct)}) has a negative minute: minutes count from the entry fill `
                    + 'and must be above 0');
            }
            pairs.push([minutes, pct]);
        }
        pairs.sort((a, b) => a[0] - b[0]);
        for (let i = 0; i + 1 < pairs.length; i += 1) {
            const [a, b] = [pairs[i], pairs[i + 1]];
            if (a[0] === b[0]) {
                return fail(`has two steps at minute ${G(a[0])}: (${G(a[0])},${G(a[1])}) and (${G(b[0])},${G(b[1])}). `
                    + 'Each step ends at its own minute, so give every step a different minute');
            }
        }
        if (pairs.length && pairs[0][0] === 0) {
            const first = pairs[0];
            const error = `step (0,${G(first[1])}) is at minute 0, which covers no time: a step lasts from the previous `
                + 'step\'s minute (the entry fill, for the first) through its own minute, so every minute must be '
                + `above 0, e.g. (30,${G(StrategyUI.scheduleExampleValue(first[1], loss, debit))}) = from the fill `
                + 'through minute 30';
            const old = StrategyUI.scheduleOldMeaning(pairs, loss, debit, structure);
            return fail(error + (old ? `. ${old}` : ''));
        }
        return result(pairs, null, { quoted });
    }

    /** (minutes, %) steps of a graduated schedule (array or "(30,50),(60,25)" text, negatives kept); [] when unreadable. */
    static scheduleSteps(value) {
        return StrategyUI.parseSchedule(value).steps;
    }

    /** 'credit' (sold premium) or 'debit' (bought premium) of a structure; null when unknown. */
    structureEffect(structure) {
        if (!structure) return null;
        const meta = this.structureMeta(structure);
        if (meta && (meta.effect === 'credit' || meta.effect === 'debit')) return meta.effect;
        if (StrategyUI.CREDIT_STRUCTURES.includes(structure)) return 'credit';
        return StrategyUI.STRUCTURE_LEGS[structure] ? 'debit' : null;
    }

    /**
     * Everything the backend says about the schedule ``name`` (GRADUATED_TP
     * / GRADUATED_SL) of ``values`` under its exit method, in its words:
     * {steps, unread, empty, errors, warnings}. ``errors`` are its refusals
     * (the first one is the field's reading), ``warnings`` its heads-ups
     * [{fields, text}] (only without a refusal of the steps), ``empty`` no
     * schedule at all (``errors`` holds the method's "needs" refusal), and
     * ``unread`` a list form only the backend reads (nothing is judged).
     * ``structures`` are the structures the exits manage (exitStructures, a
     * single one or a list): each judges the steps, and a later one's copy
     * of a message (its name in place of the first's) is said once, as the
     * backend's param_catalog._exit_report says it.
     */
    graduatedReport(name, values, structures) {
        const list = (Array.isArray(structures) ? structures : [structures]).filter(Boolean);
        const reports = (list.length ? list : [null]).map(s => this.graduatedStructureReport(name, values, s));
        const out = Object.assign({}, reports[0], { errors: [], warnings: [] });
        const seen = [new Set(), new Set()];
        const key = (text, s) => (s && s !== list[0]
            ? text.replace(new RegExp(`\\b${s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'g'), list[0]) : text);
        reports.forEach((r, i) => {
            const s = list[i] || null;
            r.errors.forEach((t) => {
                if (!seen[0].has(key(t, s))) { seen[0].add(key(t, s)); out.errors.push(t); }
            });
            r.warnings.forEach((w) => {
                if (!seen[1].has(key(w.text, s))) { seen[1].add(key(w.text, s)); out.warnings.push(w); }
            });
        });
        return out;
    }

    /** graduatedReport of one structure (null when none is known). */
    graduatedStructureReport(name, values, structure) {
        const v = values || {};
        const loss = name === 'GRADUATED_SL';
        const effect = this.structureEffect(structure);
        const debit = effect === 'debit';
        const parsed = StrategyUI.parseSchedule(v[name], loss, debit, effect ? structure : null);
        const out = { steps: parsed.steps, unread: parsed.unread, empty: false, errors: [], warnings: [] };
        if (parsed.unread) return out;
        if (parsed.error) {
            out.errors.push(`${name} ${parsed.error}.`);
        } else if (!parsed.steps.length) {
            out.empty = true;
            out.errors.push(`EXIT_METHOD=${loss ? 'graduated_sl' : 'graduated_tp'} needs ${name}, a list of (minutes `
                + `since the entry fill, %) steps, e.g. ${StrategyUI.scheduleExample(loss, debit)}.`);
        } else {
            const found = this.graduatedChecks(name, parsed.steps, v, structure);
            out.errors = found.errors;
            out.warnings = found.warnings;
            // Numbers written as text: the exit checks read them, the catalog refuses the list.
            if (!out.errors.length && parsed.quoted) out.errors.push(StrategyUI.scheduleShapeProblem(name, debit));
        }
        return out;
    }

    /**
     * What the backend refuses ({errors}) and reports as a heads-up
     * ({warnings: [{fields, text}]}) about the read steps of GRADUATED_TP /
     * GRADUATED_SL (engine_parts._graduated_tp_problems,
     * _graduated_sl_problems, _graduated_session_notes and the Profit Target
     * % / Stop Loss % notes of _analyse_exits), in its words. ``values``
     * gives PROFIT_TARGET_PCT / STOP_LOSS_PCT; heads-ups only without errors.
     */
    graduatedChecks(name, steps, values, structure) {
        const G = StrategyUI.pyG;
        const st = StrategyUI.scheduleStep;
        const S = StrategyUI.SESSION_MINUTES;
        const effect = this.structureEffect(structure);
        const debit = effect === 'debit';
        const errors = [];
        let warnings = [];
        const pct = (n) => {
            const raw = (values || {})[n];
            if (raw === undefined || raw === null || raw === '' || typeof raw === 'boolean') return 0;
            const x = Number(raw);
            return Number.isFinite(x) && x >= 0 ? x : 0;
        };
        const sl = pct('STOP_LOSS_PCT');
        if (name === 'GRADUATED_TP') {
            const loss = steps.find(s => s[1] <= 0);
            if (loss) {
                errors.push(`GRADUATED_TP step ${st(loss)} is not a profit: take-profit steps are positive percents, e.g. `
                    + `(${G(loss[0])},50) closes at a 50% profit or more through minute ${G(loss[0])}. For a loss use `
                    + `EXIT_METHOD=graduated_sl with negative steps, e.g. (${G(loss[0])},${debit ? -50 : -150}).`);
            }
            const beyond = steps.find(s => s[1] > 100);
            if (beyond && effect === 'credit') {
                errors.push(`GRADUATED_TP step ${st(beyond)} is impossible on ${structure}, a credit structure: the most a `
                    + 'credit position can keep is 100% of the credit (closing for $0). Use steps of 100 or less (50 = '
                    + 'buy back at half the credit).');
            }
            const whole = steps.find(s => s[1] === 100);
            if (whole && effect === 'credit' && !errors.length) {
                warnings.push({ fields: ['GRADUATED_TP'], text: `GRADUATED_TP step ${st(whole)} on ${structure}, a credit `
                    + 'structure, closes only once the cost to close is $0 (100% of the credit kept). Use a smaller '
                    + `target such as (${G(whole[0])},95) to close while it still costs a few cents.` });
            }
            const pt = pct('PROFIT_TARGET_PCT');
            const covered = pt > 0 ? steps.find(s => s[1] >= pt) : null;
            if (covered) {
                // (a 100% step's own heads-up is moot: the target closes first)
                warnings = [{ fields: ['GRADUATED_TP'], text: `GRADUATED_TP step ${st(covered)} has no effect: `
                    + `PROFIT_TARGET_PCT=${G(pt)} is active the whole time and closes the position first. Remove `
                    + 'PROFIT_TARGET_PCT or lower the step.' }];
            }
        } else {
            const wrong = steps.find(s => s[1] >= 0);
            const beyond = debit ? steps.find(s => s[1] < -100) : null;
            if (wrong) {
                const example = StrategyUI.scheduleExampleValue(wrong[1], true, debit);
                // (on a debit structure a flipped step beyond -100 is no example: say the range)
                const bound = debit && wrong[1] > 100 ? ' (from -100 up to just below 0 on a debit structure)' : '';
                const before = sl > 0 && !(debit && sl > 100) ? sl : 0;
                const old = StrategyUI.scheduleOldMeaning(steps, true, debit, effect ? structure : null, before);
                errors.push(`GRADUATED_SL steps are losses and must be negative${bound}: (${G(wrong[0])},${G(example)}) `
                    + `closes at a ${G(-example)}% loss through minute ${G(wrong[0])}. ${st(wrong)} is refused.`
                    + (old ? ` ${old}.` : ''));
            }
            if (beyond) {
                // (also next to a wrong-sign step: one round of fixes is enough)
                errors.push(`GRADUATED_SL step ${st(beyond)} is impossible on ${structure}, a debit structure: a bought `
                    + 'position can lose at most 100% of the debit paid. Use steps from -100 up to just below 0 '
                    + '(-50 = close once the position is worth half the debit).');
            }
            // (a refused schedule gets no heads-up)
            if (!errors.length && debit) {
                const whole = steps.find(s => s[1] === -100);
                if (whole) {
                    warnings.push({ fields: ['GRADUATED_SL'], text: `GRADUATED_SL step ${st(whole)} on ${structure}, a debit `
                        + 'structure, closes only once the position is worth $0 (a 100% loss of the debit paid). Use a '
                        + `smaller loss such as (${G(whole[0])},-90) to close while it still has value.` });
                }
            } else if (!errors.length) {
                const small = steps.find(s => s[1] > -10 && s[1] < 0);
                if (small) {
                    warnings.push({ fields: ['GRADUATED_SL'], text: `GRADUATED_SL step ${st(small)} is a ${G(-small[1])}% `
                        + `stop (it closes when the cost to close reaches ${G(1 - small[1] / 100)} x the credit): percents `
                        + 'are whole numbers, -200 means a 200% loss. Check the unit (a likely unit mistake).' });
                }
            }
        }
        if (errors.length) return { errors, warnings: [] };
        const full = steps.findIndex(s => s[0] >= S);
        if (full >= 0) {
            const first = steps[full];
            if (first[0] > S) {
                warnings.push({ fields: [name], text: `${name} step ${st(first)} ends at minute ${G(first[0])}, after a `
                    + `full session (${S} minutes, 09:30-16:00): it simply stays in force until the close, as `
                    + `(${S},${G(first[1])}) would.` });
            }
            steps.slice(full + 1).forEach((s) => {
                warnings.push({ fields: [name], text: `${name} step ${st(s)} is never in force: the step ${st(first)} `
                    + 'before it already lasts until the close.' });
            });
        }
        const last = steps[steps.length - 1];
        if (name === 'GRADUATED_SL' && last[0] >= S && sl > 0 && !(debit && sl > 100)) {
            warnings.push({ fields: ['STOP_LOSS_PCT'], text: `STOP_LOSS_PCT=${G(sl)} has no effect: under `
                + 'EXIT_METHOD=graduated_sl it applies only after the last GRADUATED_SL step, and the last step '
                + `${st(last)} lasts until the close (no position is open longer than ${S} minutes).` });
        }
        return { errors, warnings };
    }

    /**
     * Placeholder of a graduated field: an example that fits the book of the
     * structures the exits manage (exitStructures, one or a list: sold /
     * bought premium), one legal on both when none is known.
     */
    graduatedPlaceholder(name, structures) {
        const examples = StrategyUI.GRADUATED_EXAMPLES[name];
        if (!examples) return '';
        return examples[this.exitBook(structures).effect || 'neutral'];
    }

    /**
     * The visible help of a graduated field, two lines: what a step means
     * (its first example step, minutes from the entry fill, the next window,
     * the rule ending after the last step) and what the % is for the premium
     * of the structures the exits manage (exitStructures: Option Structure,
     * on a dual-range ORB its sides' structures; sold: % of the credit,
     * bought: % of the price paid; both when none is known yet).
     */
    graduatedHint(name, structures) {
        const book = this.exitBook(structures);
        const effect = book.effect;
        const [m, v] = StrategyUI.scheduleSteps(this.graduatedPlaceholder(name, structures))[0] || [30, 50];
        const G = StrategyUI.pyG;
        const labels = [...new Set(book.structures.map(s => this.structureLabel(s)))];
        const S = labels.length > 1 ? `${labels.slice(0, -1).join(', ')} and ${labels[labels.length - 1]}` : labels.join('');
        const one = labels.length <= 1;
        const sells = one ? 'sells' : 'sell';
        const buys = one ? 'buys' : 'buy';
        const step = `(${G(m)},${G(v)}) = from the entry fill through minute ${G(m)}, close at `;
        const windows = 'The next step covers the next window; after the last, the rule ends';
        if (name === 'GRADUATED_TP') {
            return [
                `${step}${G(v)}% profit or more. ${windows} (${this.messageLabel('PROFIT_TARGET_PCT')} still applies if set).`,
                {
                    credit: `${S} ${sells} premium: % of the credit kept, 100 at most (= bought back for $0).`,
                    debit: `${S} ${buys} premium: % gain on the price paid; it can exceed 100.`,
                }[effect] || 'Sold premium: % of the credit kept, 100 at most. Bought premium: % gain, can exceed 100.',
            ];
        }
        return [
            `${step}a ${G(-v)}% loss or worse. ${windows} (${this.messageLabel('STOP_LOSS_PCT')} takes over if set).`,
            {
                credit: `Negative steps. ${S} ${sells} premium: loss as a % of the credit received, any size.`,
                debit: `Negative steps. ${S} ${buys} premium: % of the price paid, down to -100 (= $0).`,
            }[effect] || 'Negative steps. Sold premium: % of the credit, any size. Bought premium: down to -100.',
        ];
    }

    /**
     * How a graduated value reads, for the line under the field:
     * {level: 'ok', text: "Reads as: 0-30 min: profit >= 50% - ..."} for a
     * valid schedule, {level: 'error', text} with the backend's words for one
     * it refuses, {level: 'unread'} for a list form only the backend reads,
     * null for none. ``values`` are the builder values with the typed one;
     * ``structures`` those the exits manage (exitStructures, one or a list).
     */
    graduatedReading(name, values, structures) {
        const value = (values || {})[name];
        if (value === null || value === undefined || (typeof value === 'string' && !value.trim())) return null;
        const loss = name === 'GRADUATED_SL';
        const report = this.graduatedReport(name, values, structures);
        if (report.unread) return { level: 'unread', text: 'Reads as: (checked by the backend on Validate)' };
        if (report.empty) return null;
        if (report.errors.length) return { level: 'error', text: report.errors[0] };
        const G = StrategyUI.pyG;
        const S = StrategyUI.SESSION_MINUTES;
        const parts = [];
        let from = 0;
        for (const [minute, pct] of report.steps) {
            if (from >= S) break;
            parts.push(`${G(from)}\u2013${G(minute)} min: ${loss ? `loss \u2265 ${G(-pct)}%` : `profit \u2265 ${G(pct)}%`}`
                + (minute >= S ? ' (to the close)' : ''));
            from = minute;
        }
        if (from < S) {
            const number = (n) => {
                const x = Number((values || {})[n]);
                return (values || {})[n] !== null && (values || {})[n] !== '' && Number.isFinite(x) && x > 0 ? x : 0;
            };
            let after = `after ${G(from)} min: rule ends`;
            if (!loss) {
                const pt = number('PROFIT_TARGET_PCT');
                after += pt ? ` (${this.messageLabel('PROFIT_TARGET_PCT')} ${G(pt)} stays active)` : ' (no % target)';
            } else {
                // (a debit position never loses more than 100%: a larger Stop Loss % never triggers)
                const sl = number('STOP_LOSS_PCT');
                const active = sl && !(this.structureEffect(this.exitBook(structures).structure) === 'debit' && sl > 100);
                after += active ? ` (${this.messageLabel('STOP_LOSS_PCT')} ${G(sl)} takes over)` : ' (no % stop)';
            }
            parts.push(after);
        }
        return { level: 'ok', text: `Reads as: ${parts.join(' \u00b7 ')}` };
    }

    /**
     * Fill the help of a graduated row (or of every one): the hint and the
     * placeholder for the structures the exits manage (exitStructures), and
     * the "Reads as" line of the typed value. A refused value is said once:
     * under the field once it is entered (the field message), on this line
     * while it is typed. While a value is typed the entered value's messages
     * and red border wait (styles.css; graduatedAria takes them out of the
     * field's description too), and a refusal waits for the step's closing
     * ")" so a half-typed step is not called unreadable.
     */
    refreshGraduatedHelp(onlyRow = null) {
        const rows = onlyRow ? [onlyRow] : [...document.querySelectorAll(
            '#paramEditor .param-row[data-param="GRADUATED_TP"], #paramEditor .param-row[data-param="GRADUATED_SL"]')];
        const structures = this.exitStructures();
        rows.forEach((row) => {
            const name = row.dataset.param;
            const input = row.querySelector('.param-value');
            const hint = row.querySelector('.graduated-hint');
            const reading = row.querySelector('.graduated-reading');
            if (!input || !hint || !reading || input.readOnly) return;
            hint.replaceChildren(...this.graduatedHint(name, structures).map((line) => {
                const span = document.createElement('span');
                span.className = 'graduated-hint-line';
                span.textContent = line;
                return span;
            }));
            input.placeholder = this.graduatedPlaceholder(name, structures);
            const typed = input.value.trim() === '' ? null : input.value.trim();
            const typing = row.dataset.typing === '1';
            const values = Object.assign({}, this._builderValues || {}, { [name]: typed });
            const result = this.graduatedReading(name, values, structures);
            const refused = !!result && result.level === 'error';
            let text = result ? StrategyUI.userWarning(result.text) : '';
            if (refused && (!typing || !/[)\]]$/.test(typed || ''))) text = '';
            reading.textContent = text;
            reading.hidden = !text;
            reading.classList.toggle('graduated-reading-error', !!text && refused);
            row.classList.toggle('graduated-typed-error', typing && !!text && refused);
            this.graduatedAria(row, input, typing, typing && !!text && refused);
        });
    }

    /**
     * aria-describedby / aria-invalid of a graduated field. While a value is
     * typed the entered value's field messages wait (hidden by styles.css):
     * they leave the description, and the field is invalid only when the
     * "Reads as" line refuses the typed text (``typedRefused``). Once the
     * value is entered or the field is left, the messages describe it again
     * and their error marks it, as renderFieldMessages left them.
     */
    graduatedAria(row, input, typing, typedRefused) {
        const box = [...row.children].find(n => n.classList.contains('field-msgs'));
        const ids = (input.getAttribute('aria-describedby') || '').split(/\s+/)
            .filter(id => id && !(box && id === box.id));
        if (box && !typing) ids.push(box.id);
        if (ids.length) input.setAttribute('aria-describedby', ids.join(' '));
        else input.removeAttribute('aria-describedby');
        const invalid = typing ? typedRefused : !!(box && box.querySelector('.field-msg-error'));
        if (invalid) input.setAttribute('aria-invalid', 'true');
        else input.removeAttribute('aria-invalid');
    }

    /** Legacy one-sided move filters and the bounds they fold into (param_catalog.LEGACY_MOVE_BOUNDS). */
    static LEGACY_MOVE_BOUNDS = {
        MOVE_FROM_OPEN: ['MOVE_FROM_OPEN_MIN', 'MOVE_FROM_OPEN_MAX'],
        MOVE_FROM_OPEN_PCT: ['MOVE_FROM_OPEN_MIN', 'MOVE_FROM_OPEN_MAX'],
        MOVE_FROM_PRIOR_CLOSE: ['MOVE_FROM_PRIOR_CLOSE_MIN', 'MOVE_FROM_PRIOR_CLOSE_MAX'],
    };

    /** [bound name, value] a legacy move folds into: positive = Min, negative = Max; null for 0 (off). */
    static legacyMoveBound(name, value) {
        if (typeof value === 'boolean' || value === null || value === undefined || value === '') return null;
        const x = Number(value);
        if (!Number.isFinite(x) || x === 0) return null;
        const [lo, hi] = StrategyUI.LEGACY_MOVE_BOUNDS[name];
        return [x > 0 ? lo : hi, x];
    }

    /**
     * Legacy move values the backend cannot fold (param_catalog._fold_legacy_moves):
     * the opposite bound is set, the target bound holds another value, or the
     * two MOVE_FROM_OPEN spellings disagree. Generation refuses them.
     */
    legacyMoveConflicts(v) {
        const L = n => this.messageLabel(n);
        const has = n => v[n] !== undefined && v[n] !== null && v[n] !== '';
        const out = [];
        const a = has('MOVE_FROM_OPEN') ? StrategyUI.legacyMoveBound('MOVE_FROM_OPEN', v.MOVE_FROM_OPEN) : null;
        const b = has('MOVE_FROM_OPEN_PCT') ? StrategyUI.legacyMoveBound('MOVE_FROM_OPEN_PCT', v.MOVE_FROM_OPEN_PCT) : null;
        const disagree = !!(a && b && (a[0] !== b[0] || a[1] !== b[1]));
        if (disagree) {
            out.push({ fields: ['MOVE_FROM_OPEN', 'MOVE_FROM_OPEN_PCT'], text: `${L('MOVE_FROM_OPEN')} ${a[1]} and `
                + `${L('MOVE_FROM_OPEN_PCT')} ${b[1]} are the same filter and disagree: set only one, or `
                + `${L('MOVE_FROM_OPEN_MIN')} / ${L('MOVE_FROM_OPEN_MAX')}.` });
        }
        Object.entries(StrategyUI.LEGACY_MOVE_BOUNDS).forEach(([legacy, [lo, hi]]) => {
            if (!has(legacy) || (disagree && legacy.startsWith('MOVE_FROM_OPEN'))) return;
            const folded = StrategyUI.legacyMoveBound(legacy, v[legacy]);
            if (!folded) return;
            const [target, value] = folded;
            const other = target === lo ? hi : lo;
            if (has(other) || (has(target) && Number(v[target]) !== value)) {
                out.push({ fields: [legacy, lo, hi], text: `${L(legacy)} ${value} (legacy: ${L(target)} ${value}) `
                    + `conflicts with ${L(lo)} ${has(lo) ? v[lo] : 'empty'} / ${L(hi)} ${has(hi) ? v[hi] : 'empty'}: `
                    + `remove the legacy value and set only the ${L(lo)} / ${L(hi)} bounds.` });
            }
        });
        return out;
    }

    /**
     * The fields a backend message is about: special leads ("Lower side:",
     * "Entry model x needs", "Strategy ID", "The FOMC blackout"), then every
     * parameter it names, first-named first. Names are matched against the
     * catalog and the values held, so a plain word is never taken for a field.
     */
    messageFields(text) {
        const raw = String(text ?? '').replace(/^Value error,\s*/i, '');
        if (/^\s*Strategy ID\b/i.test(raw)) return ['_strategy_id'];
        if (/^\s*Entry model \S+ (needs|is not available)/i.test(raw)) return ['_signal'];
        const fields = [];
        // A side's message is about its own structure row; a dual-range ORB
        // trading one STRUCTURE on both sides has no such row, so it goes to
        // the Option Structure field.
        const held0 = this._builderValues || {};
        [['Lower', 'LOWER_STRUCTURE'], ['Upper', 'UPPER_STRUCTURE']].forEach(([side, name]) => {
            if (!new RegExp(`^\\s*${side} side:`, 'i').test(raw)) return;
            const has = held0[name] !== undefined && held0[name] !== null && held0[name] !== '';
            fields.push(has ? name : '_structure');
        });
        const blackout = /^\s*The (FOMC|CPI|NFP|OpEx|OPEX) blackout/i.exec(raw);
        if (blackout) {
            const e = blackout[1].toUpperCase();
            const v = this._builderValues || {};
            [`AVOID_${e}`, `${e}_AVOIDANCE_DAYS`].forEach((n) => { if (v[n] !== undefined && !fields.includes(n)) fields.push(n); });
        }
        if (/^\s*(Choose an option structure|No STRUCTURE|Unknown STRUCTURE)/i.test(raw)) fields.push('_structure');
        const defs = this.catalogDefinitions();
        const held = this._builderValues || {};
        (raw.match(/\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\b[A-Z]{4,}\b/g) || []).forEach((tok) => {
            if (tok === 'STRUCTURE') {
                if (!fields.length) fields.push('_structure');
                return;
            }
            if ((defs[tok] || Object.prototype.hasOwnProperty.call(held, tok)) && !fields.includes(tok)) fields.push(tok);
        });
        return fields;
    }

    /**
     * Backend messages as checks: [{level, fields, text, source: 'server'}].
     * An error goes to every field it names (a conflict is on each side); a
     * warning only to its subject, the first field it names that is in the
     * builder ("Trailing Stop Sensitivity has no effect: ... Exit Method ...
     * Profit Target %" is about Trailing Stop Sensitivity, not the others).
     */
    serverChecks(errors, warnings) {
        const out = [];
        (errors || []).forEach(t => out.push({ level: 'error', fields: this.messageFields(t), text: String(t), source: 'server' }));
        (warnings || []).forEach((t) => {
            const fields = this.messageFields(t);
            const subject = fields.find(f => f !== '_signal' && this.fieldControl(f)) || fields[0];
            out.push({ level: 'warn', fields: subject ? [subject] : [], text: String(t), source: 'server' });
        });
        return out;
    }

    /**
     * Forget the last Save / Validate answer (the values changed since), and
     * a required-field problem of ``field`` once that field is edited.
     */
    clearServerChecks(field = null) {
        this._pendingChecks = (this._pendingChecks || []).filter(c => c.source === 'required'
            && !(field && c.fields.includes(field)));
    }

    /** The control a field message belongs to (a parameter row's value, or a top field). */
    fieldControl(field) {
        const id = StrategyUI.FIELD_CONTROLS[field];
        if (id) return document.getElementById(id);
        const row = document.querySelector(`#paramEditor .param-row[data-param="${CSS.escape(field)}"]`);
        return row ? row.querySelector('.param-value') : null;
    }

    /**
     * Show every check next to the field it names: a message under the
     * field (error red, warning amber), aria-invalid and a red border on an
     * error, the message linked with aria-describedby. The backend's answer
     * (last Save / Validate) replaces the live checks of a field it names;
     * a Save attempt's required-field problems stay until that field changes.
     * Returns every check shown.
     */
    renderFieldMessages() {
        const form = document.getElementById('strategyBuilderForm');
        if (!form) return [];
        form.querySelectorAll('.field-msgs').forEach(n => n.remove());
        form.querySelectorAll('[data-field-marked]').forEach((el) => {
            el.removeAttribute('aria-invalid');
            if (el.dataset.fieldMarked === 'class') el.classList.remove('input-invalid');
            const base = el.dataset.describedBase || '';
            if (base) el.setAttribute('aria-describedby', base); else el.removeAttribute('aria-describedby');
            delete el.dataset.fieldMarked;
            delete el.dataset.describedBase;
        });
        const pending = this._pendingChecks || [];
        const serverFields = new Set();
        pending.filter(c => c.source === 'server').forEach(c => c.fields.forEach(f => serverFields.add(f)));
        // A quiet check (an empty schedule a new row starts with) shows once one of
        // its ``quiet`` parameters was edited.
        const touched = this._touchedParams || new Set();
        const live = this.builderChecks().filter(c => !c.fields.some(f => serverFields.has(f))
            && !(c.quiet && !c.quiet.some(f => touched.has(f))));
        const all = [...pending, ...live];
        const byField = new Map();
        all.forEach((c) => {
            c.fields.filter(f => f !== '_signal').forEach((f) => {
                if (!this.fieldControl(f)) return;
                const list = byField.get(f) || [];
                if (!list.some(x => x.text === c.text)) list.push(c);
                byField.set(f, list);
            });
        });
        byField.forEach((list, field) => {
            const control = this.fieldControl(field);
            const box = document.createElement('div');
            box.className = 'field-msgs';
            box.id = this.nextFieldId('msg', field);
            box.dataset.field = field;
            list.sort((a, b) => (a.level === 'error' ? 0 : 1) - (b.level === 'error' ? 0 : 1)).forEach((c) => {
                const line = document.createElement('small');
                line.className = `field-msg field-msg-${c.level === 'error' ? 'error' : 'warn'}`;
                line.dataset.source = c.source || 'client';
                line.textContent = StrategyUI.userWarning(c.text);
                if (c.source === 'server') line.title = `From the backend: ${c.text}`;
                box.appendChild(line);
            });
            const row = control.closest('.param-row');
            if (row) row.appendChild(box);
            else (control.closest('.form-group') || control.parentElement).appendChild(box);
            const base = control.getAttribute('aria-describedby') || '';
            control.dataset.describedBase = base;
            control.setAttribute('aria-describedby', `${base ? `${base} ` : ''}${box.id}`);
            if (list.some(c => c.level === 'error')) {
                control.setAttribute('aria-invalid', 'true');
                control.dataset.fieldMarked = control.classList.contains('input-invalid') ? 'kept' : 'class';
                control.classList.add('input-invalid');
            } else {
                control.dataset.fieldMarked = 'kept';
            }
        });
        // A schedule being typed keeps its typed state (graduatedAria): the
        // messages just rendered wait for the commit.
        document.querySelectorAll('#paramEditor .param-row[data-typing="1"]').forEach(r => this.refreshGraduatedHelp(r));
        return all;
    }

    /** Problems of a Save attempt as checks: required fields, the gate, and every blocking live check. */
    saveChecks(name, def) {
        const checks = [];
        const req = (field, text) => checks.push({ level: 'error', fields: [field], text, source: 'required' });
        if (!name) req('_name', 'Display name is required.');
        if (!def.strategyId) req('_strategy_id', 'Strategy ID is required.');
        const idProblem = this._builderMode === 'edit' ? null : StrategyUI.strategyIdProblem(def.strategyId);
        if (idProblem) req('_strategy_id', idProblem);
        if (!def.structure) req('_structure', 'Choose an option structure. There is no default structure.');
        const status = this.modelGateStatus(this._currentModel, def.parameters);
        if (status && status.model.needs_gate) req('_signal', this.gateHintText(status));
        // The live checks are shown already; they are listed for the alert and the focus.
        // A quiet one (not shown yet) stays next to its field until that field is edited.
        this.builderChecks().filter(c => c.level === 'error')
            .forEach(c => checks.push(c.quiet ? Object.assign({}, c, { source: 'required' }) : c));
        return checks;
    }

    /** The first control a list of checks marks, in form order (name, id, model, structure, rows). */
    firstMarkedControl(checks) {
        const order = ['_name', '_strategy_id', '_signal', '_structure'];
        const fields = [];
        checks.forEach(c => c.fields.forEach((f) => { if (!fields.includes(f)) fields.push(f); }));
        const rank = (f) => {
            const i = order.indexOf(f);
            if (i >= 0) return i;
            const rows = [...document.querySelectorAll('#paramEditor .param-row[data-param]')].map(r => r.dataset.param);
            const j = rows.indexOf(f);
            return j < 0 ? Infinity : order.length + j;
        };
        fields.sort((a, b) => rank(a) - rank(b));
        for (const f of fields) {
            const control = this.fieldControl(f);
            if (control && !control.disabled && control.offsetParent !== null) return control;
            if (f === '_signal') {
                const note = document.querySelector('#builderGateHint .notice-error');
                if (note) {
                    note.tabIndex = -1;
                    return note;
                }
            }
        }
        return null;
    }

    /**
     * Mark a failed Save / Validate on the form: the checks are shown next to
     * their fields, and the first marked field gets the focus (after the
     * alert closes when one is shown).
     */
    markProblems(checks) {
        this._pendingChecks = checks.filter(c => c.source !== 'client');
        this.refreshGateHint();
        return this.firstMarkedControl(checks.filter(c => c.level === 'error'));
    }

    /** The definition Save / Validate / Preview send, plus client-side problems. */
    builderDefinition() {
        const parameters = this.collectBuilderParams();
        const structSel = document.getElementById('sbStructure');
        const structure = (structSel && structSel.value) || (parameters.STRUCTURE ? String(parameters.STRUCTURE) : '');
        if (structure) parameters.STRUCTURE = structure;
        const editing = this._builderMode === 'edit' && this._editingStrategy;
        const strategyId = editing
            ? this._editingStrategy.strategy_id
            : document.getElementById('sbStrategyId').value.trim();
        const signalType = editing
            ? this._editingStrategy.signal_type
            : document.getElementById('sbSignalType').value;
        // A new definition never sends the strike delta of a side its
        // structure does not trade (none at all for the ATM-bodied
        // short_butterfly / short_straddle / long_straddle). A saved row is
        // sent as stored; such a value is flagged next to its field instead.
        const legs = StrategyUI.STRUCTURE_LEGS[structure];
        if (!editing && legs) {
            ['SHORT_PUT_DELTA', 'SHORT_CALL_DELTA'].forEach((n) => {
                if (n in parameters && !legs.strikes.includes(n)) delete parameters[n];
            });
        }
        const problems = [];
        const idProblem = editing ? null : StrategyUI.strategyIdProblem(strategyId);
        if (idProblem) {
            problems.push(/^Strategy ID/.test(idProblem) ? idProblem
                : 'Strategy ID may only contain letters, digits, underscores and dashes (no spaces).');
        }
        if (!structure) {
            problems.push('Choose an option structure. There is no default structure.');
        }
        return { strategyId, signalType, structure, parameters, problems };
    }

    /** True when validation ran against the offline mock client, not the platform. */
    isMockValidation(result) {
        if (result && (result.data_source === 'mock' || result.mode === 'mock' || result.simulated === true)) {
            return true;
        }
        return this.dataSource === 'mock';
    }

    async ensureDataSource() {
        if (this.dataSource) return;
        try {
            const health = await api.health();
            this.setDataSource(health && health.mode);
        } catch (error) {
            void error;
        }
    }

    async validateCurrentBuilder({ showCode = false } = {}) {
        const resultEl = document.getElementById('validationResult');
        const def = this.builderDefinition();
        if (def.problems.length) {
            const checks = def.problems.map(t => ({ level: 'error', fields: this.messageFields(t).length
                ? this.messageFields(t) : (/structure/i.test(t) ? ['_structure'] : (/Strategy ID/.test(t) ? ['_strategy_id'] : [])),
            text: t, source: 'required' }));
            this.markProblems(checks);
            resultEl.innerHTML = `<span class="validation-err">${this.escape(def.problems.join('\n'))}</span>`;
            return;
        }
        resultEl.innerHTML = showCode ? 'Generating code...' : 'Validating...';

        try {
            await this.ensureDataSource();
            // The platform validates Starlark, so send the *definition* and let
            // the backend emit the source - a parameter-only stub can never pass.
            const result = await api.validateDefinition({
                strategy_id: def.strategyId || 'draft',
                signal_type: def.signalType,
                structure: def.structure,
                parameters: def.parameters,
            });
            const mock = this.isMockValidation(result);
            // Every error and warning is also shown next to the field it names.
            const serverChecks = this.serverChecks(result.errors || [], result.warnings || []);
            this.markProblems(serverChecks);
            const warnings = StrategyUI.userWarnings(result.warnings || []);
            // Which warnings found a field to sit next to (the others are only listed here).
            const placed = new Set(serverChecks.filter(c => c.level === 'warn' && c.fields.some(f => f !== '_signal' && this.fieldControl(f)))
                .map(c => StrategyUI.userWarning(c.text)));
            const marked = warnings.filter(w => placed.has(w)).length;
            const where = !marked ? 'not blocking'
                : (marked === warnings.length
                    ? `not blocking; marked next to ${warnings.length === 1 ? 'its field' : 'their fields'}`
                    : `not blocking; ${marked} of them marked next to ${marked === 1 ? 'its field' : 'their fields'}`);
            const warnHtml = warnings.length
                ? `<span class="validation-warn">${warnings.length === 1 ? 'Warning' : `${warnings.length} warnings`} `
                    + `(${where}):\n${warnings.map(w => `- ${this.escape(w)}`).join('\n')}</span>`
                : '';
            const bytes = result.code_bytes ? ` (${Number(result.code_bytes).toLocaleString()} bytes)` : '';
            if (result.valid && mock) {
                // The mock parses the Starlark (syntax, with line / column on an
                // error) but runs nothing on the platform.
                resultEl.innerHTML = '<span class="validation-mock">Mock check only: the offline mock client '
                    + 'parsed the Starlark and found no syntax problems, but this is NOT a 0dtespx platform '
                    + `validation.${bytes}</span>` + warnHtml;
            } else if (result.valid) {
                resultEl.innerHTML = `<span class="validation-ok">Valid Starlark source (checked by the 0dtespx platform).${bytes}</span>`
                    + warnHtml;
            } else {
                const detail = (result.errors || []).map(e => StrategyUI.userWarning(e)).join('\n') || 'Invalid Starlark source.';
                resultEl.innerHTML = `<span class="validation-err">${mock ? 'Mock check: ' : ''}${this.escape(detail)}</span>`
                    + warnHtml;
            }
            if (result.starlark_code) {
                this.showBuilderCode(result.starlark_code, result.code_bytes, def.strategyId || 'draft', showCode);
            } else if (showCode) {
                this.showBuilderCodeUnavailable();
            }
        } catch (error) {
            resultEl.innerHTML = `<span class="validation-err">Validation failed: ${this.escape(error.message)}</span>`;
        }
    }

    clearBuilderPreview() {
        this._previewCode = null;
        const panel = document.getElementById('builderCodePanel');
        if (panel) panel.hidden = true;
        const pre = document.getElementById('builderCode');
        if (pre) {
            pre.textContent = '';
            pre.classList.remove('code-stale');
        }
    }

    showBuilderCode(code, bytes, strategyId, open) {
        const panel = document.getElementById('builderCodePanel');
        const pre = document.getElementById('builderCode');
        const meta = document.getElementById('builderCodeMeta');
        if (!panel || !pre) return;
        this._previewCode = code;
        pre.textContent = code;
        pre.classList.remove('code-stale');
        const size = Number(bytes || new Blob([code]).size).toLocaleString();
        if (meta) {
            meta.textContent = `Generated by the backend for the current builder values (${size} bytes). `
                + 'This is the source that is validated and backtested.';
            meta.classList.remove('hint-error');
        }
        this.setDownload('downloadBuilderCodeBtn', code, `${strategyId || 'draft'}.star`);
        if (open) panel.hidden = false;
    }

    showBuilderCodeUnavailable() {
        const panel = document.getElementById('builderCodePanel');
        const pre = document.getElementById('builderCode');
        const meta = document.getElementById('builderCodeMeta');
        if (!panel || !pre) return;
        this._previewCode = null;
        pre.textContent = '';
        if (meta) {
            meta.textContent = 'No code was generated: fix the problems listed above, then preview again.';
            meta.classList.add('hint-error');
        }
        panel.hidden = false;
    }

    markPreviewStale() {
        if (!this._previewCode) return;
        const pre = document.getElementById('builderCode');
        const meta = document.getElementById('builderCodeMeta');
        if (pre) pre.classList.add('code-stale');
        if (meta) {
            meta.textContent = 'Out of date: the builder changed since this preview. Click "Preview code" to regenerate.';
            meta.classList.add('hint-error');
        }
    }

    async saveBuilder() {
        const uuid = document.getElementById('sbUuid').value;
        const name = document.getElementById('sbName').value.trim();
        const def = this.builderDefinition();
        // Every problem is marked next to its field (aria-invalid, red border,
        // message) and the first marked field gets the focus after the alert.
        const checks = this.saveChecks(name, def);
        if (checks.length) {
            const focus = this.markProblems(checks);
            const lines = [...new Set(checks.map(c => StrategyUI.userWarning(c.text)))];
            alertModal.show('Strategy Builder', `${lines.length === 1 ? 'Fix this before saving' : `Fix these ${lines.length} problems before saving`} `
                + `(marked next to the fields):\n${lines.map(t => `- ${t}`).join('\n')}`, { returnFocus: focus });
            return;
        }

        if (!uuid) {
            // POST /api/strategies refuses an existing ID with a 409 (case
            // insensitive); checking first gives the message before anything is sent.
            let existing = this.strategies;
            try {
                existing = await api.listStrategies();
            } catch (error) {
                void error;
            }
            const lower = def.strategyId.toLowerCase();
            const clash = (existing || []).find(s => String(s.strategy_id).toLowerCase() === lower);
            if (clash) {
                const check = { level: 'error', fields: ['_strategy_id'], source: 'required',
                    text: `That Strategy ID is already used by "${clash.name}" (${clash.strategy_id}). Choose a `
                        + 'different Strategy ID, or open that strategy with Edit.' };
                const focus = this.markProblems([check]);
                alertModal.show('Strategy ID already in use', check.text, { returnFocus: focus });
                return;
            }
            const status = this.modelGateStatus(this._currentModel, def.parameters);
            if (status && !(await alertModal.confirm('Entry model has no active gate',
                `${this.gateHintText(status)}\n\nSave anyway?`))) {
                return;
            }
        }

        const config = {
            name,
            strategy_id: def.strategyId,
            signal_type: def.signalType,
            parameters: uuid ? this.withRawNumbers(def.parameters) : def.parameters,
        };

        let saved;
        try {
            saved = uuid ? await api.updateStrategy(uuid, config) : await api.createStrategy(config);
        } catch (error) {
            const title = error.status === 409 ? 'Strategy ID already in use'
                : (error.status === 422 ? 'Strategy rejected by the backend' : 'Save Strategy Failed');
            const fieldChecks = this.errorChecks(error);
            const focus = this.markProblems(fieldChecks);
            const lines = this.saveErrorLines(error);
            const marked = fieldChecks.some(c => c.fields.some(f => this.fieldControl(f)));
            alertModal.show(title, (lines.length > 1 ? lines.map(t => `- ${t}`).join('\n') : (lines[0] || error.message))
                + (marked ? '\n\nThe fields concerned are marked in the builder.' : ''), { returnFocus: focus });
            return;
        }
        this.closeBuilder();
        // The save reports its own warnings; the import's chip is dropped.
        this.importWarnings.delete(uuid || (saved && saved.id));
        await this.loadStrategies();
        // Generator warnings are shown without blocking (an unchanged re-save
        // of a row with known warnings must not interrupt with a dialog),
        // worded for users like the import report.
        const warnings = StrategyUI.userWarnings(saved && Array.isArray(saved.warnings) ? saved.warnings : []);
        const shownName = (saved && saved.name) || config.name;
        // One warning per list item (as the Validate result shows them).
        this.setLibraryNotice(warnings.length
            ? `Saved "${shownName}" with ${warnings.length} generator warning${warnings.length === 1 ? '' : 's'}:`
            : `Saved "${shownName}".`, warnings.length ? 'warn' : 'info', warnings);
    }

    /**
     * A refused Save in words, one line per problem: the backend's message
     * reworded like the field marks (userWarning), led by the field it names
     * when the message does not start with it (a bare "parameters" location
     * names nothing and is dropped).
     */
    saveErrorLines(error) {
        const detail = error && error.detail;
        if (typeof detail === 'string') return [StrategyUI.userWarning(detail)];
        const items = Array.isArray(detail) ? detail : (detail ? [detail] : []);
        const leads = { strategy_id: 'Strategy ID', name: 'Display name', signal_type: 'Entry model' };
        return [...new Set(items.map((item) => {
            const raw = String(typeof item === 'string' ? item : (item && (item.msg || item.message)) || '');
            const msg = StrategyUI.userWarning(raw);
            const loc = item && Array.isArray(item.loc) ? item.loc.filter(x => !['body', 'query', 'path'].includes(x)) : [];
            let lead = null;
            if (loc[0] === 'parameters' && loc[1] !== undefined && this.catalogDefinitions()[loc[1]]) {
                lead = this.messageLabel(String(loc[1]));
            } else if (leads[loc[0]]) {
                lead = leads[loc[0]];
            }
            if (!msg) return lead ? `${lead}: rejected.` : '';
            return lead && !msg.toLowerCase().startsWith(lead.toLowerCase()) ? `${lead}: ${msg}` : msg;
        }).filter(Boolean))];
    }

    /**
     * The fields a failed POST / PUT names: a 409 is the Strategy ID; a 422
     * list maps loc strategy_id / name to those fields and parameters (or a
     * message naming parameters) to their rows.
     */
    errorChecks(error) {
        const detail = error && error.detail;
        if (error && error.status === 409) {
            return [{ level: 'error', fields: ['_strategy_id'], source: 'server',
                text: typeof detail === 'string' ? StrategyUI.userWarning(detail) : 'This Strategy ID is already in use.' }];
        }
        const items = Array.isArray(detail) ? detail : (detail ? [detail] : []);
        return items.map((item) => {
            const msg = String(typeof item === 'string' ? item : (item.msg || item.message || '')).replace(/^Value error,\s*/i, '');
            const loc = item && Array.isArray(item.loc) ? item.loc.filter(p => p !== 'body') : [];
            let fields = [];
            if (loc[0] === 'strategy_id') fields = ['_strategy_id'];
            else if (loc[0] === 'name') fields = ['_name'];
            else if (loc[0] === 'signal_type') fields = ['_signal'];
            else if (loc[0] === 'parameters' && loc[1] && this.fieldControl(String(loc[1]))) fields = [String(loc[1])];
            if (!fields.length) fields = this.messageFields(msg);
            return { level: 'error', fields, text: msg || 'Rejected.', source: 'server' };
        });
    }

    /** One-line status under the library controls (non-blocking). */
    setLibraryNotice(text, level = 'info', items = []) {
        const el = document.getElementById('libraryNotice');
        if (!el) return;
        el.textContent = text || '';
        if (text && items && items.length) {
            const ul = document.createElement('ul');
            ul.className = 'library-notice-list';
            items.forEach((t) => {
                const li = document.createElement('li');
                li.textContent = t;
                ul.appendChild(li);
            });
            el.appendChild(ul);
        }
        el.className = `library-notice notice-${level === 'warn' ? 'warn' : 'info'}`;
        el.hidden = !text;
        this.fitLibraryList();
    }

    /**
     * Re-send unedited numbers in their stored spelling (5.0 stays 5.0) so an
     * unmodified save is byte-identical. Edited values are sent as edited.
     */
    withRawNumbers(params) {
        const raws = this._rawNumbers || {};
        if (typeof JSON.rawJSON !== 'function') return params;
        const out = Object.assign({}, params);
        Object.keys(raws).forEach((name) => {
            const raw = raws[name];
            if (typeof out[name] === 'number' && Number(raw) === out[name]) {
                out[name] = JSON.rawJSON(raw);
            }
        });
        return out;
    }

    // ----- View / copy / download code -----

    setDownload(linkId, text, filename) {
        const link = document.getElementById(linkId);
        if (!link) return;
        if (this._blobUrls[linkId]) URL.revokeObjectURL(this._blobUrls[linkId]);
        const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
        this._blobUrls[linkId] = url;
        link.href = url;
        link.download = filename;
    }

    copyText(preId, button) {
        const text = document.getElementById(preId).textContent;
        const done = () => {
            if (!button) return;
            const old = button.textContent;
            button.textContent = 'Copied!';
            setTimeout(() => (button.textContent = old), 1200);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done, () => prompt('Copy failed; select and copy manually.', text));
        } else {
            prompt('Select and copy the code:', text);
        }
    }

    /**
     * Show a saved strategy's Starlark: exactly the backend generator's output
     * stored with the strategy. There is no second, client-side generator.
     */
    async viewStrategy(strategyId) {
        try {
            const strategy = await api.getStrategy(strategyId);
            this._currentStrategy = strategy;
            const modal = document.getElementById('starlarkModal');
            const code = strategy.starlark_code || '';
            document.getElementById('starlarkCode').textContent = code;
            const meta = document.getElementById('starlarkMeta');
            if (meta) {
                meta.textContent = code
                    ? `${strategy.strategy_id}.star - ${new Blob([code]).size.toLocaleString()} bytes, `
                      + 'generated by the backend from the saved parameters (the source that is validated and backtested).'
                    : 'No generated code is stored for this strategy. Open it with Edit and save to regenerate.';
            }
            this.setDownload('downloadStarlarkBtn', code, `${strategy.strategy_id || 'strategy'}.star`);
            this.renderProvenance('starlarkProvenance', strategy);
            modalManager.open(modal, { initialFocus: '#copyStarlarkBtn' });
        } catch (error) {
            alertModal.show('Load Strategy Failed', error.message);
        }
    }

    async deleteStrategy(strategyId) {
        const s = this.strategies.find(x => x.id === strategyId);
        const label = s ? `"${s.name}" (${s.strategy_id})` : 'this strategy';
        if (!(await alertModal.confirm('Delete Strategy', `Delete ${label}? This cannot be undone.`,
            { danger: true, okLabel: 'Delete' }))) {
            return;
        }

        try {
            await api.deleteStrategy(strategyId);
            const wasSelected = this.selectedIds.delete(strategyId);
            await this.loadStrategies();
            if (wasSelected) {
                this.setSelectionNotice('Removed 1 deleted strategy', {
                    announce: `${s ? `\u201c${s.name}\u201d` : 'A selected strategy'} was deleted and removed from the selection.`,
                });
            }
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
            `Are you sure you want to delete all ${count} strategies? This cannot be undone.`,
            { danger: true, okLabel: 'Delete all' }
        ))) {
            return;
        }

        try {
            await api.deleteAllStrategies();
            const had = this.selectedIds.size;
            this.selectedIds.clear();
            await this.loadStrategies();
            if (had) {
                this.setSelectionNotice(`Removed ${had} deleted strateg${had === 1 ? 'y' : 'ies'}`, {
                    announce: `All strategies were deleted; the selection (${had}) was cleared.`,
                });
            }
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
            reader.onload = async (ev) => {
                let data;
                try {
                    data = JSON.parse(ev.target.result);
                } catch (error) {
                    alertModal.show('Import Strategies Failed', `${file.name} is not valid JSON: ${error.message}`);
                    return;
                }
                try {
                    await this.importStrategyFile(data);
                } catch (error) {
                    alertModal.show('Import Strategies Failed', error.message);
                }
            };

            reader.readAsText(file);
        };

        input.click();
    }

    /**
     * A parsed import file: a bare list, {strategies: [...]}, or a schema 2.0
     * file (samples/strategies_import.json) whose ``excluded`` list is counted
     * (with its reasons) but never imported.
     */
    async importStrategyFile(data) {
        if (Array.isArray(data)) return this.importStrategyList(data);
        if (!data || typeof data !== 'object' || !Array.isArray(data.strategies)) {
            alertModal.show('Import Strategies', 'The file has no "strategies" list.');
            return null;
        }
        const extra = {};
        if (data.schema_version !== undefined && data.schema_version !== null) extra.schema_version = String(data.schema_version);
        if (Array.isArray(data.excluded)) extra.excluded = data.excluded;
        return this.importStrategyList(data.strategies, extra);
    }

    /**
     * Import definitions. IDs that break the Strategy ID pattern are refused,
     * and overwriting existing IDs (the import upserts by strategy_id) needs
     * an explicit confirmation. The report says how many were created vs updated.
     */
    async importStrategyList(list, extra = {}) {
        const items = Array.isArray(list) ? list : [];
        const excluded = Array.isArray(extra.excluded) ? extra.excluded : [];
        if (!items.length) {
            alertModal.show('Import Strategies', excluded.length
                ? `The file contains no importable strategies (${excluded.length} excluded by the file).`
                : 'The file contains no strategies.');
            return null;
        }
        const invalid = items.filter(s => !s || !StrategyUI.STRATEGY_ID_PATTERN.test(String(s.strategy_id ?? s.id ?? '')));
        const valid = items.filter(s => !invalid.includes(s));

        let existing = this.strategies;
        try {
            existing = await api.listStrategies();
        } catch (error) {
            void error;
        }
        const existingIds = new Set((existing || []).map(s => s.strategy_id));
        const ids = valid.map(s => String(s.strategy_id ?? s.id));
        const overwrites = [...new Set(ids.filter(id => existingIds.has(id)))];
        const seen = new Set();
        const repeated = [...new Set(ids.filter(id => (seen.has(id) ? true : (seen.add(id), false))))];

        if (!valid.length) {
            alertModal.show('Import Strategies', 'Nothing imported: every entry has an invalid Strategy ID '
                + '(letters, digits, underscores and dashes only).');
            return null;
        }
        if (overwrites.length || repeated.length) {
            const lines = [];
            if (overwrites.length) {
                lines.push(`${overwrites.length} existing strategies will be OVERWRITTEN: ${overwrites.slice(0, 20).join(', ')}`
                    + (overwrites.length > 20 ? ', ...' : ''));
            }
            if (repeated.length) {
                lines.push(`The file repeats these IDs (the last copy wins): ${repeated.slice(0, 20).join(', ')}`);
            }
            if (!(await alertModal.confirm('Import Strategies', `${lines.join('\n')}\n\nContinue?`))) return null;
        }

        // Whole rows are sent: source / unsupported / notes are stored with the definition.
        const result = await api.importStrategies(valid, extra);
        // Generator warnings exist only in this answer: keep them for the cards.
        ((result && Array.isArray(result.results)) ? result.results : []).forEach((x) => {
            if (!x || !x.ok || !x.id) return;
            const warnings = Array.isArray(x.warnings)
                ? x.warnings.map(String).filter(Boolean).map(w => StrategyUI.userWarning(w)) : [];
            if (warnings.length) this.importWarnings.set(x.id, warnings);
            else this.importWarnings.delete(x.id);
        });
        await this.loadStrategies();
        const report = StrategyUI.importReport(result, { total: items.length, invalid, excluded, sent: valid.length });
        this.lastImport = report;
        this.setLibraryNotice(report.summary, report.rejected.length || invalid.length || report.warned ? 'warn' : 'info');
        alertModal.showContent('Import Strategies', StrategyUI.importReportNode(report));
        return report;
    }

    /** Readable names of the canonical file's excluded categories (unknown slugs are de-slugged). */
    static EXCLUDED_CATEGORY_LABELS = {
        multi_dte: 'not 0DTE (multi-day expiry)',
        external_signal: 'external signal',
        duplicate: 'duplicate',
        platform_data: 'needs data the platform lacks',
        not_expressible: 'not expressible',
        other: 'other',
    };

    static excludedCategoryLabel(slug) {
        const key = String(slug || 'other');
        return StrategyUI.EXCLUDED_CATEGORY_LABELS[key] || key.replace(/_/g, ' ');
    }

    /**
     * A generator message worded for users (import report, Save notice,
     * Validate result, field messages): maintenance steps that name backend
     * source files become a plain sentence and paths are dropped; internal
     * tokens get their catalog wording ("Sessions Outside the Event Calendar
     * (OUTSIDE_EVENT_CALENDAR)" -> "Sessions Outside the Event Calendar", the
     * older OUTSIDE_EVENT_CALENDAR=SKIP_SESSION -> "Sessions Outside the Event
     * Calendar = Skip session", 'event_calendar_gap' -> "an event-calendar gap",
     * "bullish structure pcs" -> "bullish structure Put credit spread"); entry
     * model and exit method codes get their names
     * ("Entry model iv" -> 'The entry model "VIX regime entry"',
     * trailing_profit -> "trailing profit"); the calendar-gap heads-up keeps
     * its exact end date and the days left (mergeCalendarWarnings lists one
     * event kind's near-duplicates once).
     */
    static userWarning(text) {
        let out = String(text ?? '').trim().replace(/^Value error,\s*/i, '');
        // The 409 of POST /api/strategies, worded like the form's own check.
        out = out.replace(/^A strategy with ID '([^']*)' already exists \('(.*)'\)\.\s*Choose a different Strategy ID, or edit that strategy\.?$/s,
            (m, id, name) => `That Strategy ID is already used by "${name}" (${id}). Choose a different Strategy ID, `
                + 'or open that strategy with Edit.');
        out = out.replace(/\s*Add the new dates to [\w./\\-]+\.py\.?/g,
            ' Later sessions need an update of the backtester\'s bundled event calendar.');
        out = out.replace(/\b(?:backend|frontend)[\\/][\w./\\-]+\.py\b/g, 'the backtester\'s configuration');
        out = out.replace(/(?:\b[A-Za-z]:)?(?:[\\/][\w.-]+){2,}\.(?:py|js|json|db)\b/g, 'a backtester file');
        out = out.replace(/covers sessions (\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2}) \(the bundled event dates\) and (?:ends in (\d+) (days?)|ended (\d+) (days?) ago)/g,
            (m, from, to, left, d1, ago, d2) => `covers only the bundled event dates (${from} to ${to}), which `
                + (left !== undefined ? `end in ${left} ${d1}` : `ended ${ago} ${d2} ago`));
        out = out.replace(/,?\s*logged as '?event_calendar_gap'?/g, ', logged as an event-calendar gap');
        const ui = typeof strategyUI !== 'undefined' ? strategyUI : null;
        if (ui && ui.signalCatalog) {
            const model = key => (ui.entryModel(key) ? `"${ui.entryModelLabel(key)}"` : null);
            out = out.replace(/\bEntry model ([a-z_]+) (needs|is not available)\b/g, (m, key, verb) => (
                model(key) ? `The entry model ${model(key)} ${verb}` : m));
            out = out.replace(/\b(?:use )?signal_type ([a-z_]+)\b/g, (m, key) => (
                model(key) ? `${m.startsWith('use ') ? 'choose ' : ''}the entry model ${model(key)}` : m));
        }
        out = out.replace(/\bsignal_type\b/g, 'entry model');
        if (ui && ui.paramCatalog) out = ui.humanizeTokens(out);
        // Exit method codes left in running text ("trailing_profit / trailing_stop"), as the dropdown names them.
        out = out.replace(/\b(trailing_profit|trailing_stop|graduated_tp|graduated_sl)\b/g, (m) => {
            const words = StrategyUI.exitMethodShortLabel(m);
            return words.charAt(0).toLowerCase() + words.slice(1);
        });
        return out.replace(/\s{2,}/g, ' ').trim();
    }

    /** userWarning of every message, identical results listed once, one event kind's calendar heads-ups merged. */
    static userWarnings(list) {
        return StrategyUI.mergeCalendarWarnings([...new Set((list || []).map(w => StrategyUI.userWarning(w)).filter(Boolean))]);
    }

    /**
     * The calendar-gap heads-up of a worded warning: {key, end} (the same
     * event kind and effect share a key; ``end`` is the last bundled date),
     * else null.
     */
    static calendarWarning(text) {
        const m = /^The (.+?) blackout covers only the bundled event dates \((\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})\), which (?:end in \d+ days?|ended \d+ days? ago)(.*)$/s
            .exec(String(text || ''));
        return m ? { key: `calendar|${m[1]}|${m[2]}|${m[4]}`, end: m[3] } : null;
    }

    /** A warning's group: one event kind's calendar heads-ups share one, any other text is its own. */
    static warningKey(text) {
        const cal = StrategyUI.calendarWarning(text);
        return cal ? cal.key : String(text);
    }

    /**
     * Calendar heads-ups of one event kind differing only in their end date
     * (each strategy's blackout window ends the coverage on another day) are
     * listed once: the earliest end, i.e. the fewest days left, is kept.
     */
    static mergeCalendarWarnings(list) {
        const out = [];
        const at = new Map();
        const ends = new Map();
        (list || []).forEach((w) => {
            const cal = StrategyUI.calendarWarning(w);
            if (!cal) {
                out.push(w);
                return;
            }
            ends.set(cal.key, (ends.get(cal.key) || new Set()).add(cal.end));
            if (!at.has(cal.key)) {
                at.set(cal.key, out.length);
                out.push(w);
                return;
            }
            const i = at.get(cal.key);
            if (cal.end < StrategyUI.calendarWarning(out[i]).end) out[i] = w;
        });
        // Each strategy's blackout window ends the coverage on its own day (the
        // builder shows a strategy its own date): a merged line names the span.
        at.forEach((i, key) => {
            const days = [...ends.get(key)].sort();
            if (days.length > 1) {
                out[i] = `${out[i].replace(/\.?\s*$/, '')}. The last covered day depends on each strategy's blackout `
                    + `window: ${days[0]} to ${days[days.length - 1]} across these strategies.`;
            }
        });
        return out;
    }

    /** A catalog label for running text: without its unit note ("Short Put Delta (fraction)" -> "Short Put Delta"). */
    messageLabel(name) {
        return this.paramLabel(name).replace(/\s*\((?:fraction|clock|\$|\$\/share|Minutes|points|Contracts)\)\s*$/, '');
    }

    /** The value part of NAME=value in words (structure names, enum spellings, on / off, empty). */
    messageValue(name, raw) {
        const value = String(raw).replace(/^'(.*)'$/, '$1');
        if (value === 'None' || value === 'null') return 'empty';
        if (['STRUCTURE', 'LOWER_STRUCTURE', 'UPPER_STRUCTURE'].includes(name)) return this.structureLabel(value);
        const def = this.catalogDefinitions()[name] || {};
        if (def.param_type === 'boolean' || /^(true|false)$/i.test(value)) {
            if (/^true$/i.test(value)) return 'on';
            if (/^false$/i.test(value)) return 'off';
        }
        if (name === 'EXIT_METHOD') return StrategyUI.exitMethodShortLabel(value);
        if (def.param_type === 'select') return StrategyUI.humanizeEnum(value);
        return value;
    }

    /**
     * "Catalog label (KEY)", the way backend messages name a setting
     * (param_catalog.setting_text: "Sessions Outside the Event Calendar
     * (OUTSIDE_EVENT_CALENDAR)"), as the label once in messageLabel's words:
     * the key is not repeated as a second label. The label is matched
     * literally (labels can hold parentheses: "IV Minimum (annualised %)");
     * a key in parentheses after other words ("the daily SMA filter
     * (DAILY_SMA_DAYS)") is left to the token rules.
     */
    collapseSettingTexts(text) {
        const defs = this.catalogDefinitions();
        let out = String(text);
        const keys = new Set();
        out.replace(/\(([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z]{4,})\)/g, (m, key) => {
            if (defs[key]) keys.add(key);
            return m;
        });
        const literal = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        keys.forEach((key) => {
            const words = this.messageLabel(key);
            // Longest first: "Short Put Delta (fraction)" before "Short Put Delta".
            const labels = [...new Set([defs[key].label, this.paramLabel(key), words].filter(Boolean).map(String))]
                .sort((a, b) => b.length - a.length);
            const pattern = new RegExp(`(?<![A-Za-z0-9])(?:${labels.map(literal).join('|')})\\s*\\(${key}\\)`, 'g');
            out = out.replace(pattern, () => words);
        });
        return out;
    }

    /** Catalog wording for the parameter names, NAME=value pairs and structure codes of a message. */
    humanizeTokens(text) {
        const defs = this.catalogDefinitions();
        const structures = new Set(((this.signalCatalog && this.signalCatalog.structures) || []).map(x => x.value)
            .concat(Object.keys(StrategyUI.STRUCTURE_LEGS)));
        // "Label (KEY)" first, so the NAME=value and bare-KEY rules below never word the key a second time.
        let out = this.collapseSettingTexts(text);
        out = out.replace(/\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z]{4,})=('[^']*'|[^\s,;)]+?)(?=[\s,;)]|[.:](?:\s|$)|$)/g, (m, name, value) => (
            defs[name] ? `${this.messageLabel(name)} = ${this.messageValue(name, value)}` : m));
        out = out.replace(/\b(STRUCTURE|structure) ([a-z][a-z_]*)\b/g, (m, word, code) => (
            structures.has(code) ? `${word === 'STRUCTURE' ? 'Option Structure' : 'structure'} ${this.structureLabel(code)}` : m));
        out = out.replace(/\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\b/g, (m, name) => (defs[name] ? this.messageLabel(name) : m));
        out = out.replace(/(^|[\s(/,])(pcs|ccs|ic|short_[a-z_]+|long_[a-z_]+|put_debit_spread|call_debit_spread)(?=[\s,.:;)/]|$)/g,
            (m, lead, code) => (structures.has(code) ? `${lead}${this.structureLabel(code)}` : m));
        return out;
    }

    /** "Name (strategy_id)" of an import result row. */
    static importWho(x) {
        if (x.name && x.strategy_id) return `${x.name} (${x.strategy_id})`;
        return x.name || x.strategy_id || `entry ${Number(x.index) + 1}`;
    }

    /**
     * What an import did, from the backend's StrategyImportResponse
     * ({imported, created, updated, failed, excluded, errors, results}):
     * imported (new / updated), skipped here (invalid ID), rejected by the
     * backend with each reason, excluded by the file (never imported) by
     * category, and the generator warnings grouped by their text (one line
     * per distinct warning with the strategies it applies to). ``text`` is
     * the same report as plain text; importReportNode() renders it.
     */
    static importReport(result, { total, invalid = [], excluded = [], sent = 0 } = {}) {
        const r = result || {};
        const results = Array.isArray(r.results) ? r.results : [];
        const imported = Number(r.imported || 0);
        const created = Number.isFinite(Number(r.created)) ? Number(r.created) : null;
        const updated = Number.isFinite(Number(r.updated)) ? Number(r.updated) : null;
        const rejected = results.length
            ? results.filter(x => x && !x.ok).map(x => ({
                id: x.strategy_id || (x.name ? `"${x.name}"` : `entry ${Number(x.index) + 1}`),
                reasons: (x.errors && x.errors.length ? x.errors : ['not stored']).map(String),
            }))
            : (r.errors || []).map(line => ({ id: '', reasons: [String(line)] }));
        const warned = results.filter(x => x && x.ok && x.warnings && x.warnings.length);
        const excludedCount = Number.isFinite(Number(r.excluded)) && Number(r.excluded) > 0 ? Number(r.excluded) : excluded.length;
        const byCategory = {};
        const excludedBy = {};
        excluded.forEach((x) => {
            const c = (x && (x.category || x.reason_category)) || 'other';
            byCategory[c] = (byCategory[c] || 0) + 1;
            (excludedBy[c] = excludedBy[c] || []).push(x);
        });
        // Identical warnings (after rewording) are listed once, with their
        // strategies; one event kind's calendar heads-ups are one line (the
        // earliest end of the bundled dates, the fewest days left).
        const groups = new Map();
        warned.forEach((x) => {
            StrategyUI.userWarnings(x.warnings).forEach((w) => {
                const key = StrategyUI.warningKey(w);
                const g = groups.get(key) || { text: w, who: [] };
                const cal = StrategyUI.calendarWarning(w);
                if (cal && cal.end < StrategyUI.calendarWarning(g.text).end) g.text = w;
                g.who.push(StrategyUI.importWho(x));
                groups.set(key, g);
            });
        });
        const warningGroups = [...groups.values()].sort((a, b) => b.who.length - a.who.length);
        const warningCount = warned.reduce((n, x) => n + x.warnings.length, 0);

        const split = created !== null && updated !== null ? `: ${created} new, ${updated} updated` : '';
        const headline = `Imported ${imported} of ${total} strategies${split}.`;
        const sections = [];
        if (rejected.length) {
            sections.push({
                key: 'rejected', level: 'error', open: true,
                title: `Rejected by the backend: ${rejected.length}`,
                items: rejected.map(x => ({ text: `${x.id ? `${x.id}: ` : ''}${x.reasons.join('; ')}` })),
            });
        }
        if (invalid.length) {
            sections.push({
                key: 'skipped', level: 'error', open: true,
                title: `Skipped ${invalid.length} with an invalid Strategy ID (not sent)`,
                items: invalid.map(x => ({ text: JSON.stringify(x && (x.strategy_id ?? x.id)) })),
            });
        }
        if (warned.length) {
            sections.push({
                key: 'warnings', level: 'warn', open: true,
                title: `Warnings: ${warned.length} imported strateg${warned.length === 1 ? 'y has' : 'ies have'} `
                    + `generator warnings (marked on their cards until saved again)`,
                items: warningGroups.map(g => ({
                    text: g.who.length === 1 ? `${g.text} (${g.who[0]})` : `${g.text} (${g.who.length} strategies)`,
                    detail: g.who.length > 1 ? { title: `The ${g.who.length} strategies`, items: g.who } : null,
                })),
            });
        }
        if (excludedCount) {
            const cats = Object.entries(byCategory).sort((a, b) => b[1] - a[1]);
            sections.push({
                key: 'excluded', level: 'info', open: false,
                title: `Excluded by the file (not importable, never sent as strategies): ${excludedCount}`
                    + (cats.length ? ` (${cats.map(([c, n]) => `${StrategyUI.excludedCategoryLabel(c)}: ${n}`).join(', ')})` : '') + '.',
                groups: cats.map(([c, n]) => ({
                    title: `${StrategyUI.excludedCategoryLabel(c)} (${n})`,
                    items: excludedBy[c].map(x => `${(x && (x.strategy_id || x.name)) || 'entry'}${x && x.reason ? `: ${x.reason}` : ''}`),
                })),
            });
        }

        const lines = [headline];
        sections.forEach((sec) => {
            lines.push(sec.title);
            (sec.items || []).forEach((it) => {
                lines.push(`- ${it.text}`);
                if (it.detail) it.detail.items.forEach(w => lines.push(`    ${w}`));
            });
            (sec.groups || []).forEach((g) => {
                lines.push(`  ${g.title}`);
                g.items.forEach(t => lines.push(`  - ${t}`));
            });
        });
        const done = created !== null && updated !== null
            ? [created ? `${created} new` : '', updated ? `${updated} updated` : ''].filter(Boolean).join(', ') || '0 stored'
            : `${imported} imported`;
        const summary = `Last import: ${done}`
            + `${invalid.length ? `, ${invalid.length} skipped` : ''}`
            + `${rejected.length ? `, ${rejected.length} rejected` : ''}`
            + `${excludedCount ? `, ${excludedCount} excluded by the file` : ''}`
            + `${warned.length ? `, ${warningCount} generator warning${warningCount === 1 ? '' : 's'} across `
                + `${warned.length} strateg${warned.length === 1 ? 'y' : 'ies'} (marked on their cards)` : ''}.`;
        return { imported, created, updated, skipped: invalid.length, rejected, excluded: excludedCount,
            byCategory, warned: warned.length, warningGroups, sent, total, headline, sections,
            text: lines.join('\n'), summary };
    }

    /** The import report as sections (collapsible lists), built with textContent only. */
    static importReportNode(report) {
        const el = (tag, cls, text) => {
            const node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text !== undefined) node.textContent = text;
            return node;
        };
        const root = el('div', 'import-report');
        root.appendChild(el('p', 'import-headline', report.headline));
        report.sections.forEach((sec) => {
            const box = el('details', `import-section import-${sec.key} import-level-${sec.level}`);
            box.open = !!sec.open;
            box.dataset.section = sec.key;
            box.appendChild(el('summary', 'import-section-title', sec.title));
            if (sec.items && sec.items.length) {
                const ul = el('ul', 'import-list');
                sec.items.forEach((it) => {
                    const li = el('li', '', '');
                    li.appendChild(el('span', 'import-item-text', it.text));
                    if (it.detail) {
                        const more = el('details', 'import-item-detail');
                        more.appendChild(el('summary', '', it.detail.title));
                        const inner = el('ul', 'import-sublist');
                        it.detail.items.forEach(t => inner.appendChild(el('li', '', t)));
                        more.appendChild(inner);
                        li.appendChild(more);
                    }
                    ul.appendChild(li);
                });
                box.appendChild(ul);
            }
            (sec.groups || []).forEach((g) => {
                const sub = el('details', 'import-group');
                sub.appendChild(el('summary', '', g.title));
                const ul = el('ul', 'import-sublist');
                g.items.forEach(t => ul.appendChild(el('li', '', t)));
                sub.appendChild(ul);
                box.appendChild(sub);
            });
            root.appendChild(box);
        });
        return root;
    }

    exportStrategies() {
        if (this.strategies.length === 0) {
            alertModal.show('Strategy Library', 'No strategies to export');
            return;
        }

        // Re-importable schema 2.0 rows: the definition plus its provenance
        // (database ids and the generated code are regenerated on import).
        const rows = this.strategies.map((s) => {
            const row = { strategy_id: s.strategy_id, name: s.name, signal_type: s.signal_type, parameters: s.parameters || {} };
            ['source', 'unsupported', 'notes'].forEach((k) => {
                if (s[k] !== null && s[k] !== undefined && s[k] !== '') row[k] = s[k];
            });
            return row;
        });
        const dataStr = JSON.stringify({ schema_version: '2.0', exported_at: new Date().toISOString(), strategies: rows }, null, 2);
        const dataBlob = new Blob([dataStr], { type: 'application/json' });
        const url = URL.createObjectURL(dataBlob);

        const link = document.createElement('a');
        link.href = url;
        link.download = `strategies_export_${Date.now()}.json`;
        link.click();

        URL.revokeObjectURL(url);
    }

    // ----- Sweep ranges -----

    /**
     * Backend cap on the candidates (backtests) one sweep may evaluate, summed
     * over its strategies (optimizers/params.py MAX_TRIAL_BUDGET). It bounds
     * the work, not the size of the search space.
     */
    static MAX_TRIAL_BUDGET = 5000;

    /** Backend cap on the values one range expands to (grid.py). */
    static MAX_RANGE_VALUES = 10000;

    static WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'];

    static WEEKDAY_LETTERS = ['M', 'T', 'W', 'R', 'F'];

    /**
     * Decode a DAYS_OF_WEEK value (list of names / 3-letter abbreviations, or a
     * compact "MTWRF" string) to weekday indexes 0-4, sorted and de-duplicated.
     * Returns null when any part cannot be decoded.
     */
    static decodeDays(value) {
        const abbr = { MON: 0, TUE: 1, WED: 2, THU: 3, FRI: 4 };
        const letters = { M: 0, T: 1, W: 2, R: 3, F: 4 };
        const out = new Set();
        const items = Array.isArray(value) ? value : String(value ?? '').split(/[\s,]+/);
        for (const item of items) {
            const tok = String(item).trim().toUpperCase();
            if (!tok) continue;
            const full = StrategyUI.WEEKDAYS.findIndex(d => d.toUpperCase() === tok);
            if (full >= 0) { out.add(full); continue; }
            if (tok in abbr) { out.add(abbr[tok]); continue; }
            if (/^[MTWRF]+$/.test(tok)) { [...tok].forEach(c => out.add(letters[c])); continue; }
            return null;
        }
        return out.size ? [...out].sort((a, b) => a - b) : null;
    }

    /** Compact letter code ("MWF"): unambiguous for the backend's DAYS_OF_WEEK decoder. */
    static daysCode(indexes) {
        return indexes.map(i => StrategyUI.WEEKDAY_LETTERS[i]).join('');
    }

    static daysLabel(indexes) {
        if (indexes.length === 5) return 'Mon\u2013Fri';
        return indexes.map(i => StrategyUI.WEEKDAYS[i].slice(0, 3)).join(', ');
    }

    /** Values of one range exactly as the backend expands {min, max, increment}. */
    static rangeCount(min, max, increment) {
        if (!(increment > 0)) return { error: 'Increment must be greater than 0.' };
        if (min > max) return { error: 'Min must not be greater than Max.' };
        // grid.py appends min, min+inc, ... while value <= max + 1e-9.
        const count = Math.floor((max - min) / increment + 1e-9) + 1;
        if (count > StrategyUI.MAX_RANGE_VALUES) {
            return { error: `Expands to ${count.toLocaleString()} values (limit ${StrategyUI.MAX_RANGE_VALUES.toLocaleString()}).` };
        }
        return { count, last: min + (count - 1) * increment };
    }

    static parseNumberToken(token) {
        const t = String(token).trim();
        if (!/^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(t)) return null;
        const n = Number(t);
        return Number.isFinite(n) ? n : null;
    }

    /**
     * Read the compact per-step sweep text `([15,60,5],[30,50,5])` (one
     * [minutesMin,minutesMax,increment] and [pctMin,pctMax,increment] per step)
     * into [[mLo,mHi,mI],[pLo,pHi,pI]] pairs, or null when the text is not that
     * shape. Mirrors param_catalog.expand_graduated_step_ranges.
     */
    static parseGraduatedStepRanges(text) {
        const t = String(text ?? '').trim();
        const triple = '\\[\\s*(-?[0-9]+(?:\\.[0-9]+)?)\\s*,\\s*(-?[0-9]+(?:\\.[0-9]+)?)\\s*,\\s*(-?[0-9]+(?:\\.[0-9]+)?)\\s*\\]';
        const re = new RegExp(triple, 'g');
        const found = [];
        let match;
        while ((match = re.exec(t)) !== null) found.push([Number(match[1]), Number(match[2]), Number(match[3])]);
        const residue = t.replace(new RegExp(triple, 'g'), '')
            .replace(/[\[\](), ]/g, '');
        if (!found.length || residue || found.length % 2) return null;
        const pairs = [];
        for (let i = 0; i < found.length; i += 2) pairs.push([found[i], found[i + 1]]);
        return pairs;
    }

    /**
     * Expand compact per-step ranges against a base schedule, mirroring
     * param_catalog.expand_graduated_step_ranges: each step gets a minutes and
     * a % range; the Cartesian product of them all is the sweep. Returns
     * {values, base} (canonical schedule text) or {error}.
     */
    static expandGraduatedStepRanges(pairs, base, name, swept) {
        const parsed = StrategyUI.parseSchedule(base);
        if (parsed.error) return { error: `"${base}" is not a ${name} schedule: ${parsed.error}.` };
        if (!parsed.steps.length) return { error: `${name} needs a base schedule to sweep, e.g. "(30,50),(60,25)".` };
        // ``swept``: the 0-based steps the ranges rewrite. Without it the pairs
        // are the swept steps, in the base's order: fewer than the base has,
        // the later steps stay at their base value; more, the extra pairs name
        // steps the base does not have (their first value becomes that step's).
        if (swept == null && pairs.length > parsed.steps.length) {
            const baseCount = parsed.steps.length;
            parsed.steps = parsed.steps.concat(Array.from(
                { length: pairs.length - baseCount }, (_, offset) => {
                    const pair = pairs[baseCount + offset];
                    return [pair[0][0], pair[1][0]];
                }));
        }
        const steps = parsed.steps;
        // The pairs are the swept steps, in the base's order: fewer than the
        // base has means the later steps stay at their base value (the step
        // fields' "one filled row" is the same case).
        const indexes = Array.isArray(swept) ? swept : Array.from({ length: pairs.length }, (_, i) => i);
        if (!indexes.length || indexes.some(i => !Number.isInteger(i) || i < 0 || i >= steps.length)) {
            return { error: `${name} names step index ${indexes.join(', ')} outside its ${steps.length}-step base schedule.` };
        }
        const span = (lo, hi, step) => {
            const out = [];
            const count = Math.floor((hi - lo) / step + 1e-9) + 1;
            for (let i = 0; i < count; i += 1) out.push(Number((lo + i * step).toPrecision(12)));
            return out;
        };
        // Every step is an axis: a swept step with its range, the others pinned
        // at their base value (one value, so they never vary).
        const perAxis = [];
        for (let index = 0; index < steps.length; index += 1) {
            const position = indexes.indexOf(index);
            if (position === -1) {
                perAxis.push([[steps[index][0]], [steps[index][1]]]);
                continue;
            }
            const [minutes, pct] = pairs[position];
            let problem = null;
            for (const [lo, hi, inc] of [minutes, pct]) {
                if (![lo, hi, inc].every(Number.isFinite)) {
                    problem = `${name} step ${index + 1} ranges must use finite numbers.`;
                } else if (!(inc > 0)) {
                    problem = `${name} step ${index + 1} needs an increment above zero.`;
                } else if (lo > hi) {
                    problem = `${name} step ${index + 1} has a minimum ${lo} above its maximum ${hi}.`;
                } else {
                    const expanded = StrategyUI.rangeCount(lo, hi, inc);
                    if (expanded.error) problem = `${name} step ${index + 1}: ${expanded.error}`;
                }
                if (problem) break;
            }
            if (problem) return { error: problem };
            perAxis.push([span(...minutes), span(...pct)]);
        }
        // Cartesian product, step 1's whole range before step 2's (as the
        // backend's grid does), every combination canonicalised.
        let combinations = [[]];
        perAxis.forEach((axis) => {
            const next = [];
            combinations.forEach((prefix) => {
                axis[0].forEach((minute) => axis[1].forEach((pct) => next.push([...prefix, [minute, pct]])));
            });
            combinations = next;
        });
        if (combinations.length > StrategyUI.MAX_RANGE_VALUES) {
            return { error: `${name} expands to ${combinations.length.toLocaleString()} schedules `
                + `(limit ${StrategyUI.MAX_RANGE_VALUES.toLocaleString()}).` };
        }
        const baseText = StrategyUI.canonicalScheduleText(base);
        const out = [];
        for (const combination of combinations) {
            const pairsOf = steps.map((step, index) => [combination[index][0], combination[index][1]]);
            const minutes = pairsOf.map(p => p[0]);
            if (new Set(minutes).size !== minutes.length) {
                return { error: `${name} puts two steps at one minute (${minutes.join(', ')}); `
                    + `the swept minutes must never meet another step\u2019s. The base\u2019s minutes are `
                    + steps.map(s => StrategyUI.pyG(s[0])).join(', ') + '.' };
            }
            const text = pairsOf.map(p => `(${StrategyUI.pyG(p[0])},${StrategyUI.pyG(p[1])})`).join(',');
            if (!out.includes(text)) out.push(text);
        }
        return { values: out, base: baseText };
    }

    /** The compact text of parsed per-step ranges: "([15,60,5],[30,50,5])". */
    static graduatedRangesText(pairs) {
        return pairs.map(([minutes, pct]) =>
            `([${minutes.join(',')}],[${pct.join(',')}])`).join(',');
    }

    /** Parse HH:MM (24-hour ET) into minutes since midnight, or null. */
    static parseClockMinutes(token) {
        const t = String(token ?? '').trim();
        const m = t.match(/^(\d{1,2}):(\d{2})$/);
        if (!m) return null;
        const h = Number(m[1]);
        const min = Number(m[2]);
        if (!Number.isInteger(h) || !Number.isInteger(min) || h < 0 || h > 23 || min < 0 || min > 59) return null;
        return h * 60 + min;
    }

    static formatClockMinutes(total) {
        const h = String(Math.floor(total / 60)).padStart(2, '0');
        const m = String(total % 60).padStart(2, '0');
        return `${h}:${m}`;
    }

    static ENTRY_FIRST_MIN = 9 * 60 + 31;  // 09:31 EST
    static ENTRY_LAST_START_MIN = 15 * 60 + 59;  // 15:59 EST
    static ENTRY_CLOSE_MIN = 16 * 60;  // 16:00 EST (exclusive window end)

    isSweepable(name, def) {
        if (name === 'SCAN_INTERVAL_MINUTES') return false;
        if (name === 'DAYS_OF_WEEK' || name === 'ENTRY_TIME_START') return true;
        if (!def) return false;
        if (def.param_type === 'graduated') return true;  // schedules are values-only
        if (def.sweep_min != null && def.sweep_max != null) return true;
        return Array.isArray(def.sweep_values) && def.sweep_values.length > 0;
    }

    sweepKind(name, def) {
        if (name === 'DAYS_OF_WEEK') return 'days';
        if (name === 'ENTRY_TIME_START') return 'time';
        if (def && def.param_type === 'graduated') return 'graduated';
        if (def && def.sweep_min != null && def.sweep_max != null) return 'range';
        return 'values';
    }

    setEntryMode(mode) {
        const values = this._builderValues || {};
        if (mode === 'window') {
            values.ENTRY_MODE = 'window';
            if (values.ENTRY_TIME_START == null || values.ENTRY_TIME_START === '') values.ENTRY_TIME_START = '09:45';
            if (values.ENTRY_WINDOW_MINUTES == null && values.ENTRY_TIME_END == null) values.ENTRY_WINDOW_MINUTES = 5;
            delete values.SCAN_INTERVAL_MINUTES;
            if (!values.CONDITION_POLICY) values.CONDITION_POLICY = 'first_match';
        } else {
            values.ENTRY_MODE = 'exact';
            delete values.ENTRY_WINDOW_MINUTES;
            delete values.SCAN_INTERVAL_MINUTES;
            delete values.CONDITION_POLICY;
        }
        this._builderValues = values;
        this.markPreviewStale();
        this.renderBuilderTabs();
    }

    syncEntryModeUI() {
        const exactBtn = document.getElementById('entryModeExactBtn');
        const windowBtn = document.getElementById('entryModeWindowBtn');
        const hint = document.getElementById('entryModeHint');
        if (!exactBtn || !windowBtn) return;
        const v = this._builderValues || {};
        const isWindow = v.ENTRY_MODE === 'window' || v.ENTRY_WINDOW_MINUTES != null || v.SCAN_INTERVAL_MINUTES != null;
        exactBtn.setAttribute('aria-pressed', String(!isWindow));
        windowBtn.setAttribute('aria-pressed', String(isWindow));
        exactBtn.classList.toggle('btn-primary', !isWindow);
        windowBtn.classList.toggle('btn-primary', isWindow);
        if (!hint) return;
        hint.classList.remove('hint-error', 'hint-warn');
        if (!isWindow) {
            hint.textContent = 'Single-timestamp entry (legacy compatible).';
            return;
        }
        const parseMin = (t) => {
            const mins = StrategyUI.parseClockMinutes(t);
            return mins != null && mins >= 570 && mins <= StrategyUI.ENTRY_LAST_START_MIN ? mins : null;
        };
        const sm = parseMin(v.ENTRY_TIME_START);
        const em = v.ENTRY_WINDOW_MINUTES != null && sm != null ? sm + Number(v.ENTRY_WINDOW_MINUTES) : StrategyUI.parseClockMinutes(v.ENTRY_TIME_END);
        if (sm == null) {
            hint.textContent = 'Earliest entry window time must be between 09:31 and 15:59 EST.';
            hint.classList.add('hint-error');
        } else if (em == null || em <= sm || em > StrategyUI.ENTRY_CLOSE_MIN) {
            hint.textContent = 'Window end must be after start and at or before 16:00 EST.';
            hint.classList.add('hint-error');
        } else {
            const dur = em - sm;
            const endStr = StrategyUI.formatClockMinutes(em);
            hint.textContent = `Window ${v.ENTRY_TIME_START}–${endStr} (${dur} min), 1-min scan, first match.`;
        }
    }

    /** Sweepable params of the selected strategies with their current values. */
    sweepCandidates() {
        const defs = this.catalogDefinitions();
        const map = new Map();
        this.getSelectedStrategies().forEach((strategy) => {
            Object.entries(strategy.parameters || {}).forEach(([name, value]) => {
                if (!this.isSweepable(name, defs[name])) return;
                const entry = map.get(name) || { name, def: defs[name] || {}, values: [], strategies: 0 };
                entry.values.push(value);
                entry.strategies += 1;
                map.set(name, entry);
            });
        });
        // Always offer Earliest Entry Window Time and Entry Window Duration
        // when at least one strategy is selected (1-minute scan is always used).
        if (this.getSelectedStrategies().length) {
            ['ENTRY_TIME_START', 'ENTRY_WINDOW_MINUTES'].forEach((name) => {
                if (!map.has(name) && defs[name] && this.isSweepable(name, defs[name])) {
                    const fallback = name === 'ENTRY_TIME_START'
                        ? ['09:31']
                        : (defs[name].sweep_min != null ? [defs[name].sweep_min] : []);
                    map.set(name, { name, def: defs[name], values: fallback, strategies: this.getSelectedStrategies().length });
                }
            });
        }
        // Alphabetical, the two ends of a pair in reading order (Min before Max).
        return [...map.values()].sort((a, b) => {
            const ka = StrategyUI.pairKey(a.name);
            const kb = StrategyUI.pairKey(b.name);
            return ka < kb ? -1 : (ka > kb ? 1 : 0);
        });
    }

    /** Untouched rows are prefilled from the selected strategies' own values. */
    sweepPrefill(candidate) {
        const { name, def } = candidate;
        const kind = this.sweepKind(name, def);
        const state = { touched: false, include: false, min: '', max: '', increment: '', values: '', days: [], axes: {} };
        if (kind === 'graduated') {
            const schedules = [...new Set(candidate.values
                .map(v => StrategyUI.canonicalScheduleText(v))
                .filter(Boolean))];
            state.values = schedules.join('; ');
            // Axis fields start blank: the catalog defaults are placeholders,
            // not values, so a fresh row stays in schedule-list mode.
        } else if (kind === 'range') {
            const nums = candidate.values.map(Number).filter(Number.isFinite);
            if (nums.length) {
                state.min = String(Math.min(...nums));
                state.max = String(Math.max(...nums));
            } else {
                state.min = def.sweep_min != null ? String(def.sweep_min) : '';
                state.max = def.sweep_max != null ? String(def.sweep_max) : '';
            }
            state.increment = def.sweep_step != null ? String(def.sweep_step) : '';
        } else if (kind === 'time') {
            const mins = candidate.values
                .map(v => StrategyUI.parseClockMinutes(v))
                .filter(m => m != null && m >= StrategyUI.ENTRY_FIRST_MIN && m <= StrategyUI.ENTRY_LAST_START_MIN);
            if (mins.length) {
                state.min = StrategyUI.formatClockMinutes(Math.min(...mins));
                state.max = StrategyUI.formatClockMinutes(Math.max(...mins));
            } else {
                state.min = '09:31';
                state.max = '10:30';
            }
            state.increment = '5';
        } else if (kind === 'days') {
            const codes = candidate.values
                .map(v => StrategyUI.decodeDays(v))
                .filter(Boolean)
                .map(ix => StrategyUI.daysCode(ix));
            state.days = [...new Set(codes)];
        }
        return state;
    }

    /** Weekday sets offered for DAYS_OF_WEEK: the strategies' own sets, then the catalog's. */
    dayPresets(candidate) {
        const presets = [];
        const seen = new Set();
        const add = (indexes, source) => {
            if (!indexes) return;
            const code = StrategyUI.daysCode(indexes);
            if (seen.has(code)) return;
            seen.add(code);
            presets.push({ code, label: StrategyUI.daysLabel(indexes), source });
        };
        candidate.values.forEach(v => add(StrategyUI.decodeDays(v), 'current'));
        const catalogValues = (candidate.def && candidate.def.sweep_values) || [];
        catalogValues.forEach(v => add(StrategyUI.decodeDays(v), 'catalog'));
        [[0, 1, 2, 3, 4], [0], [1], [2], [3], [4]].forEach(ix => add(ix, 'catalog'));
        return presets;
    }

    /**
     * Render one row per sweepable parameter of the selected strategies. A row
     * is sent only when its "Sweep" box is ticked, and then exactly as shown.
     */
    refreshSweepRanges() {
        const panel = document.getElementById('sweepRanges');
        if (!panel) return;

        const candidates = this.sweepCandidates();
        const selectedCount = this.getSelectedStrategies().length;
        panel.innerHTML = '';

        if (!candidates.length) {
            panel.innerHTML = selectedCount
                ? '<p class="empty-note">The selected strategies have no sweepable parameters.</p>'
                : '<p class="empty-note">Select strategies to list their sweepable parameters.</p>';
            this.updateTotalCombinations();
            return;
        }

        const header = document.createElement('div');
        header.className = 'sweep-ranges-header';
        ['Sweep', 'Parameter', 'Min', 'Max', 'Increment', 'Values (overrides range)', 'Count'].forEach((t, i) => {
            const span = document.createElement('span');
            span.className = i === 1 ? 'sweep-range-name' : 'sweep-range-field';
            span.textContent = t;
            header.appendChild(span);
        });
        panel.appendChild(header);

        // Group sweep rows explicitly by section (Entry Timing first, then
        // Entry Filters, Strike Selection, Exits, etc.) so related controls sit together.
        const SECTION_ORDER = [
            'Entry Timing',
            'Entry Filters',
            'Entry ORB Filters',
            'Entry Technical Filters',
            'Allocation',
            'Strike Selection',
            'Profit Target',
            'Monitored Stops',
            'Trailing Stops',
            'Exit Miscellaneous',
            'Exit Method',
        ];
        const bySection = new Map();
        candidates.forEach((candidate) => {
            const sec = (candidate.def && candidate.def.section) || 'Other Parameters';
            if (!bySection.has(sec)) bySection.set(sec, []);
            bySection.get(sec).push(candidate);
        });
        const orderedSections = [...bySection.keys()].sort((a, b) => {
            const ia = SECTION_ORDER.indexOf(a);
            const ib = SECTION_ORDER.indexOf(b);
            const ra = ia === -1 ? Infinity : ia;
            const rb = ib === -1 ? Infinity : ib;
            return ra !== rb ? ra - rb : a.localeCompare(b);
        });
        orderedSections.forEach((secName) => {
            const heading = document.createElement('div');
            heading.className = 'sweep-section-heading';
            heading.textContent = secName;
            panel.appendChild(heading);
            bySection.get(secName).forEach(candidate => panel.appendChild(this.buildSweepRow(candidate, selectedCount)));
        });
        this.updateTotalCombinations();
    }

    /** Canonical text of a graduated schedule (sorted by minute, whole numbers exact), or '' when unreadable. */
    static canonicalScheduleText(value) {
        const parsed = StrategyUI.parseSchedule(value);
        if (parsed.error || !parsed.steps.length) return '';
        return parsed.steps.map(step => `(${StrategyUI.pyG(step[0])},${StrategyUI.pyG(step[1])})`).join(',');
    }

    describeCurrent(candidate, selectedCount) {
        const vals = candidate.values;
        let text;
        if (candidate.name === 'DAYS_OF_WEEK') {
            const labels = [...new Set(vals.map(v => {
                const ix = StrategyUI.decodeDays(v);
                return ix ? StrategyUI.daysLabel(ix) : JSON.stringify(v);
            }))];
            text = labels.join(' | ');
        } else if (candidate.def && candidate.def.param_type === 'graduated') {
            text = [...new Set(vals.map(v => StrategyUI.canonicalScheduleText(v) || String(v)))].join(' | ');
        } else {
            const nums = vals.map(Number);
            if (nums.every(Number.isFinite)) {
                const lo = Math.min(...nums);
                const hi = Math.max(...nums);
                text = lo === hi ? String(lo) : `${lo} \u2013 ${hi}`;
            } else {
                text = [...new Set(vals.map(v => String(v)))].join(', ');
            }
        }
        const share = candidate.strategies < selectedCount
            ? ` (in ${candidate.strategies} of ${selectedCount} selected)`
            : '';
        return `current: ${text}${share}`;
    }

    buildSweepRow(candidate, selectedCount) {
        const { name, def } = candidate;
        const kind = this.sweepKind(name, def);
        const existing = this._sweepState[name];
        const state = existing && existing.touched ? existing : this.sweepPrefill(candidate);
        this._sweepState[name] = state;

        const row = document.createElement('div');
        row.className = 'sweep-range-row';
        row.dataset.param = name;
        row.dataset.kind = kind;

        const include = document.createElement('input');
        include.type = 'checkbox';
        include.className = 'sweep-include';
        include.checked = !!state.include;
        include.title = 'Sweep this parameter (unticked rows are not sent)';
        const rowLabel = this.paramLabel(name);
        include.setAttribute('aria-label', `Sweep ${rowLabel}`);
        row.appendChild(include);

        const nameCell = document.createElement('div');
        nameCell.className = 'sweep-range-name';
        const label = document.createElement('span');
        label.className = 'sweep-range-label';
        label.textContent = this.paramLabel(name);
        label.title = name;
        nameCell.appendChild(label);
        const chip = this.sweepUnitChip(name, def);
        if (chip) nameCell.appendChild(chip);
        const current = document.createElement('small');
        current.className = 'sweep-current';
        current.textContent = this.describeCurrent(candidate, selectedCount);
        nameCell.appendChild(current);
        row.appendChild(nameCell);

        const inputs = [];
        const markTouched = () => {
            state.touched = true;
        };
        // Set by a range row with a catalog suggestion (the note's button).
        let applyCatalog = null;

        if (kind === 'days') {
            const box = document.createElement('div');
            box.className = 'sweep-days';
            this.dayPresets(candidate).forEach((preset) => {
                const lab = document.createElement('label');
                lab.className = 'sweep-day-option';
                lab.title = `Sent as "${preset.code}"`;
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.className = 'sweep-day';
                cb.value = preset.code;
                cb.checked = state.days.includes(preset.code);
                lab.appendChild(cb);
                lab.appendChild(document.createTextNode(` ${preset.label}${preset.source === 'current' ? ' (current)' : ''}`));
                box.appendChild(lab);
                cb.addEventListener('change', () => {
                    markTouched();
                    state.include = true;
                    include.checked = true;
                    state.days = [...box.querySelectorAll('.sweep-day:checked')].map(x => x.value);
                    this.updateTotalCombinations();
                });
            });
            row.appendChild(box);
        } else {
            const fieldNames = { min: 'minimum', max: 'maximum', increment: 'increment' };
            const mk = (cls, key, placeholder) => {
                const input = document.createElement('input');
                const isNum = kind === 'range' || (kind === 'time' && key === 'increment');
                input.type = isNum ? 'number' : 'text';
                if (input.type === 'number') input.step = kind === 'time' ? '1' : 'any';
                if (kind === 'time' && key === 'increment') input.min = '1';
                input.className = cls;
                input.setAttribute('aria-label', `${rowLabel} ${fieldNames[key]}${kind === 'time' && key === 'increment' ? ' (minutes)' : ''}`);
                input.placeholder = placeholder;
                input.value = state[key] ?? '';
                input.dataset.key = key;
                inputs.push(input);
                return input;
            };
            const minInput = mk('sweep-min', 'min', kind === 'time' ? '09:31' : (def.sweep_min != null ? String(def.sweep_min) : 'min'));
            const maxInput = mk('sweep-max', 'max', kind === 'time' ? '15:59' : (def.sweep_max != null ? String(def.sweep_max) : 'max'));
            const stepInput = mk('sweep-increment', 'increment', kind === 'time' ? '5' : (def.sweep_step != null ? String(def.sweep_step) : 'step'));
            if (kind === 'values' || kind === 'graduated') {
                [minInput, maxInput, stepInput].forEach((el) => { el.disabled = true; el.placeholder = '\u2014'; });
            }
            let catalogHint = kind === 'graduated'
                ? 'Sweep a range per step below ([minutesMin,minutesMax,increment],[pctMin,pctMax,increment] '
                + 'against this strategy\u2019s own schedule), or list whole schedules in Values, separated by ";".'
                : kind === 'time'
                ? 'EST session time: earliest 09:31, latest start 15:59 (window end ≤ 16:00). Increment in minutes.'
                : (def.sweep_min != null
                    ? `Catalog suggestion: ${def.sweep_min} to ${def.sweep_max} step ${def.sweep_step ?? 1}`
                    : '');
            if (catalogHint && def.unit_method_param && chip && chip.dataset.unit !== def.unit) {
                const info = StrategyUI.UNIT_INFO[def.unit];
                catalogHint += ` (${info ? info.chip : def.unit}, the default method's unit; check it against the strategies' method)`;
            }
            [minInput, maxInput, stepInput].forEach((el) => { if (catalogHint) el.title = catalogHint; });

            const valuesInput = document.createElement('input');
            valuesInput.type = 'text';
            valuesInput.className = 'sweep-values';
            valuesInput.setAttribute('aria-label', kind === 'graduated'
                ? `${rowLabel} schedules (one schedule per line separated by ";"), or compact ranges ([15,60,5],[30,50,5])`
                : `${rowLabel} values (comma-separated)`);
            valuesInput.placeholder = kind === 'graduated'
                ? (Array.isArray(def.sweep_values) && def.sweep_values.length
                    ? def.sweep_values.join('; ')
                    : '(30,50),(60,25); (30,40),(90,20)')
                : kind === 'time'
                ? '09:35, 09:45, 10:00'
                : (Array.isArray(def.sweep_values) && def.sweep_values.length
                    ? def.sweep_values.join(', ')
                    : 'a, b, c');
            valuesInput.value = state.values || '';
            valuesInput.dataset.key = 'values';
            inputs.push(valuesInput);

            row.appendChild(minInput);
            row.appendChild(maxInput);
            row.appendChild(stepInput);
            row.appendChild(valuesInput);

            // Graduated per-step sweep: one group per step of the strategy's
            // own schedule, each with a minutes range and a % range. They send
            // {ranges, base}, or -- typed in the schedule box -- the same
            // compact text expanded right here.
            const stepGroups = [];
            if (kind === 'graduated') {
                const ownSchedule = candidate.values
                    .map(v => StrategyUI.canonicalScheduleText(v))
                    .filter(Boolean)[0];
                state.base = (state.base && String(state.base).trim()) || ownSchedule || '';
                const loss = name === 'GRADUATED_SL';

                const renderSteps = () => {
                    // The ranges rewrite the schedule named by the box, else
                    // the strategy's own (the row's base).
                    const box = StrategyUI.parseSchedule(String(valuesInput.value || ''));
                    const base = (!box.error && box.steps.length) ? box.steps : StrategyUI.parseSchedule(state.base).steps;
                    stepGroups.forEach((g) => g.remove());
                    stepGroups.length = 0;
                    if (!base.length) return;
                    base.forEach((step, index) => {
                        const group = document.createElement('div');
                        group.className = 'sweep-graduated-axes';
                        group.dataset.step = String(index);
                        const heading = document.createElement('span');
                        heading.className = 'sweep-graduated-axis-heading';
                        heading.textContent = `Step ${index + 1}: (${StrategyUI.pyG(step[0])},${StrategyUI.pyG(step[1])})`;
                        group.appendChild(heading);
                        if (!state.stepRanges) state.stepRanges = [];
                        const saved = state.stepRanges[index] || { minutes: '', pct: '' };
                        [['minutes', 'Step minutes (min, max, increment)', saved.minutes],
                         ['pct', (loss ? 'Loss % (min, max, increment)' : 'Profit % (min, max, increment)'), saved.pct],
                        ].forEach(([axis, hint, value]) => {
                            const el = document.createElement('input');
                            el.type = 'text';
                            el.className = 'sweep-axis-range';
                            el.dataset.axis = axis;
                            el.dataset.step = String(index);
                            el.setAttribute('aria-label', `${rowLabel} ${hint} for step ${index + 1}`);
                            el.placeholder = 'min, max, increment';
                            el.value = value || '';
                            el.title = `${hint}, counted from the entry fill: the range rewrites this step's `
                                + `${axis === 'minutes' ? 'minute' : 'per cent'} and the other steps stay as they are.`;
                            group.appendChild(el);
                            el.addEventListener('input', () => {
                                markTouched();
                                if (!state.stepRanges[index]) state.stepRanges[index] = { minutes: '', pct: '' };
                                state.stepRanges[index][axis] = el.value;
                                state.include = true;
                                include.checked = true;
                                this.updateTotalCombinations();
                            });
                        });
                        const groupErr = document.createElement('div');
                        groupErr.className = 'sweep-axis-error';
                        group.appendChild(groupErr);
                        stepGroups.push(group);
                        row.appendChild(group);
                    });
                };
                renderSteps();
            }
            const syncDisabled = () => {
                if (kind !== 'range' && kind !== 'time') return;
                const hasValues = valuesInput.value.trim() !== '';
                [minInput, maxInput, stepInput].forEach((el) => {
                    el.disabled = hasValues;
                    el.title = hasValues ? 'Ignored: the Values list is sent instead of the range' : catalogHint;
                });
            };
            syncDisabled();
            inputs.forEach((el) => {
                el.addEventListener('input', () => {
                    markTouched();
                    state[el.dataset.key] = el.value;
                    state.include = true;
                    include.checked = true;
                    syncDisabled();
                    this.updateTotalCombinations();
                });
            });
            if (kind === 'range' && def.sweep_min != null && def.sweep_max != null) {
                applyCatalog = () => {
                    markTouched();
                    minInput.value = String(def.sweep_min);
                    maxInput.value = String(def.sweep_max);
                    stepInput.value = String(def.sweep_step ?? 1);
                    valuesInput.value = '';
                    Object.assign(state, {
                        min: minInput.value, max: maxInput.value, increment: stepInput.value, values: '', include: true,
                    });
                    include.checked = true;
                    syncDisabled();
                    this.updateTotalCombinations();
                };
            }
        }

        include.addEventListener('change', () => {
            markTouched();
            state.include = include.checked;
            this.updateTotalCombinations();
        });

        const count = document.createElement('span');
        count.className = 'sweep-count';
        row.appendChild(count);

        const err = document.createElement('div');
        err.className = 'sweep-row-error';
        row.appendChild(err);

        // What the ticked row sends when that is easy to miss: a Values list
        // replacing the range, or a single value (the row does not vary).
        const note = document.createElement('div');
        note.className = 'sweep-row-note';
        note.hidden = true;
        const noteText = document.createElement('span');
        noteText.className = 'sweep-row-note-text';
        note.appendChild(noteText);
        if (applyCatalog) {
            const apply = document.createElement('button');
            apply.type = 'button';
            apply.className = 'btn btn-sm sweep-apply-catalog';
            apply.textContent = `Use catalog range ${def.sweep_min}\u2013${def.sweep_max} step ${def.sweep_step ?? 1}`;
            apply.setAttribute('aria-label', `${rowLabel}: use the catalog range ${def.sweep_min} to ${def.sweep_max} step ${def.sweep_step ?? 1}`);
            apply.hidden = true;
            apply.addEventListener('click', applyCatalog);
            note.appendChild(apply);
        }
        row.appendChild(note);

        row.classList.toggle('sweep-row-off', !state.include);
        return row;
    }

    /**
     * The row note for an evaluated row: a Values list that replaces the
     * range, or a row that sweeps a single value. Returns {text, single,
     * offerCatalog}.
     */
    sweepRowNote(row, res) {
        const out = { text: '', single: false, offerCatalog: false };
        if (!res.include || res.error) return out;
        const kind = row.dataset.kind;
        const def = this.catalogDefinitions()[res.name] || {};
        const listed = res.payload && Array.isArray(res.payload.values);
        out.single = res.count === 1;
        if (res.rangeNote) {
            out.text = res.rangeNote;
            if (out.single) out.text += ' Only 1 schedule: this row does not vary.';
            return out;
        }
        if (kind === 'range' && listed) {
            out.text = `Using the ${res.count.toLocaleString()} listed value${res.count === 1 ? '' : 's'}; `
                + 'Min, Max and Increment are ignored.';
            if (res.repeatNote) out.text += ` ${res.repeatNote}`;
            if (out.single) out.text += ' Only 1 value: this row does not vary. List more values, or clear the list to sweep the range.';
            if (res.boundNote) out.text += ` ${res.boundNote}`;
            return out;
        }
        if (!out.single) {
            out.text = [res.repeatNote, res.boundNote].filter(Boolean).join(' ');
            return out;
        }
        if (res.repeatNote) out.text = `${res.repeatNote} `;
        if (kind === 'days') {
            out.text = 'Only 1 weekday set: this row does not vary. Tick more sets to compare them.';
        } else if (kind === 'values') {
            out.text += 'Only 1 value: this row does not vary. List more values to compare them.';
        } else if (kind === 'graduated') {
            out.text += 'Only 1 schedule: this row does not vary. List more schedules to compare them.';
        } else {
            const catalog = def.sweep_min != null && def.sweep_max != null;
            const p = res.payload || {};
            out.offerCatalog = catalog && !(Number(p.min) === Number(def.sweep_min)
                && Number(p.max) === Number(def.sweep_max) && Number(p.increment) === Number(def.sweep_step ?? 1));
            out.text = `Only 1 value (${p.min}): this row does not vary. Widen Min / Max`
                + (out.offerCatalog ? ', or:' : '.');
        }
        return out;
    }

    /**
     * Swept values (lo..hi) the selected strategies' own bounds refuse: a
     * target strike delta outside a strategy's Min / Max Delta (on a side its
     * credit structure sells by delta), or a signed move bound that crosses the
     * strategy's other bound. {error} blocks the plan; {note} explains the
     * bounds that apply; null when none applies.
     */
    sweepBoundConflict(name, lo, hi) {
        const target = /^SHORT_(PUT|CALL)_DELTA$/.exec(name);
        const move = /^(MOVE_FROM_OPEN|MOVE_FROM_PRIOR_CLOSE)_(MIN|MAX)$/.exec(name);
        if (!target && !move) return null;
        const num = (v) => {
            if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
            const x = Number(v);
            return Number.isFinite(x) ? x : null;
        };
        const L = n => this.messageLabel(n);
        const bad = [];
        const bounded = [];
        this.getSelectedStrategies().forEach((s) => {
            const p = s.parameters || {};
            if (!Object.prototype.hasOwnProperty.call(p, name)) return;
            const who = s.name || s.strategy_id;
            if (target) {
                const side = target[1];
                if (!this.deltaSoldSides(String(p.STRUCTURE || '')).includes(side)) return;
                const bmin = num(p[`SHORT_${side}_DELTA_MIN`]);
                const bmax = num(p[`SHORT_${side}_DELTA_MAX`]);
                if (bmin === null && bmax === null) return;
                const span = `${bmin ?? 'open'} to ${bmax ?? 'open'}`;
                bounded.push(`${who}: ${span}`);
                if ((bmin !== null && lo < bmin - 1e-12) || (bmax !== null && hi > bmax + 1e-12)) bad.push(`${who} (${span})`);
            } else {
                const other = move[2] === 'MIN' ? `${move[1]}_MAX` : `${move[1]}_MIN`;
                const ov = num(p[other]);
                if (ov === null) return;
                bounded.push(`${who}: ${L(other)} ${ov}`);
                if (move[2] === 'MIN' ? hi > ov + 1e-12 : lo < ov - 1e-12) bad.push(`${who} (${L(other)} ${ov})`);
            }
        });
        const range = lo === hi ? String(lo) : `${lo} to ${hi}`;
        if (target) {
            const bounds = `${L(`SHORT_${target[1]}_DELTA_MIN`)} / ${L(`SHORT_${target[1]}_DELTA_MAX`)}`;
            if (bad.length) {
                return { error: `Swept ${range} leaves the ${bounds} bounds of ${bad.join(', ')}: a target delta `
                    + 'must stay inside its strategy\'s bounds (min \u2264 target \u2264 max) or the backend refuses the '
                    + 'candidate. Keep the values inside the bounds, or deselect that strategy.' };
            }
            if (bounded.length) {
                return { note: `A swept target delta must stay inside each strategy's ${bounds} bounds (${bounded.join('; ')}).` };
            }
            return null;
        }
        if (bad.length) {
            return { error: `Swept ${range} crosses the other bound of ${bad.join(', ')}: ${L(`${move[1]}_MIN`)} above `
                + `${L(`${move[1]}_MAX`)} lets no move pass and the backend refuses it. Keep the values on their side of that bound.` };
        }
        if (bounded.length) {
            return { note: `The swept ${move[2] === 'MIN' ? 'minimum' : 'maximum'} must stay on its side of each strategy's `
                + `other bound (${bounded.join('; ')}).` };
        }
        return null;
    }

    /**
     * Why swept ``values`` of ``name`` would be refused for a selected
     * strategy that defines it, by the builder's own checks of a definition
     * (a credit Profit Target % above 100, a VIX band with no level inside,
     * an exit time at the first session minute...): the row's error, or null.
     * Only what the swept value causes counts (a strategy whose stored value
     * fails the same check is left to the backend). A long range is checked
     * at its ends and a spread of steps; answers are kept per values list.
     */
    sweepValueRefusal(name, values) {
        if (!Array.isArray(values) || !values.length) return null;
        let probe = values;
        if (probe.length > 40) {
            const step = (probe.length - 1) / 39;
            probe = [...new Set(Array.from({ length: 40 }, (x, i) => probe[Math.round(i * step)]))];
        }
        const selection = this.getSelectedStrategies();
        const key = `${name}|${JSON.stringify(probe)}|${selection.map(x => x.id).join(',')}|${this._libraryVersion || 0}`;
        this._valueChecks = this._valueChecks || new Map();
        if (this._valueChecks.has(key)) return this._valueChecks.get(key);
        const hits = [];
        selection.forEach((strategy) => {
            const p = strategy.parameters || {};
            if (!Object.prototype.hasOwnProperty.call(p, name)) return;
            const structure = String(p.STRUCTURE || '');
            const model = this.resolveModelKey(strategy.signal_type);
            const own = c => c.level === 'error' && c.fields.includes(name);
            if (this.builderChecks(p, structure, model).some(own)) return;
            const bad = [];
            let reason = null;
            probe.forEach((value) => {
                const found = this.builderChecks(Object.assign({}, p, { [name]: value }), structure, model).find(own);
                if (!found) return;
                bad.push(value);
                if (!reason) reason = found.text;
            });
            if (bad.length) hits.push({ who: strategy.name || strategy.strategy_id, bad, reason });
        });
        let out = null;
        if (hits.length) {
            const first = hits[0];
            const shown = first.bad.slice(0, 4).join(', ') + (first.bad.length > 4 ? ', \u2026' : '');
            const others = hits.length > 1 ? ` (and for ${hits.length - 1} other selected strateg${hits.length === 2 ? 'y' : 'ies'})` : '';
            out = `${shown} ${first.bad.length === 1 ? 'is' : 'are'} refused for "${first.who}"${others}: `
                + `${StrategyUI.userWarning(first.reason)} Keep the swept values to what the strategy allows, or deselect it.`;
        }
        if (this._valueChecks.size > 200) this._valueChecks.clear();
        this._valueChecks.set(key, out);
        return out;
    }

    /** Evaluate one rendered row: what it would send, how many values, or why it cannot. */
    evaluateSweepRow(row) {
        const name = row.dataset.param;
        const kind = row.dataset.kind;
        const def = this.catalogDefinitions()[name] || {};
        const include = row.querySelector('.sweep-include').checked;
        const result = { name, include, payload: null, count: 0, error: null };

        if (kind === 'days') {
            const codes = [...row.querySelectorAll('.sweep-day:checked')].map(cb => cb.value);
            if (!codes.length) {
                result.error = 'Tick at least one weekday set.';
                return result;
            }
            result.payload = { values: codes };
            result.count = codes.length;
            return result;
        }

        const read = (cls) => {
            const el = row.querySelector(cls);
            return el ? el.value.trim() : '';
        };

        if (kind === 'graduated') {
            // A schedule typed in the box may itself be the compact ranges
            // "([15,60,5],[30,50,5])": expand it here so the count, the Values
            // preview and the payload agree on the same schedules.
            const boxText = String(read('.sweep-values') || '').trim();
            const boxIsRanges = !!StrategyUI.parseGraduatedStepRanges(boxText);
            const rowState = this._sweepState[name] || {};
            const baseText = boxIsRanges ? rowState.base : boxText;

            const stepGroups = [...row.querySelectorAll('.sweep-graduated-axes')];
            // With compact ranges in the box, the step fields are only a mirror
            // of them, so they must not be read as a sweep of their own.
            const filledGroups = boxIsRanges ? [] : stepGroups.filter((g) =>
                [...g.querySelectorAll('input')].some(el => el.value.trim() !== ''));
            if (boxIsRanges) {
                // Compact ranges typed in the box: complete on their own (every
                // step they name is an axis), expanded against the row's base.
                // They also fill the step fields, so the numbers stay visible.
                const typed = StrategyUI.parseGraduatedStepRanges(boxText) || [];
                typed.forEach((pair, index) => {
                    const group = stepGroups[index];
                    if (!group) return;
                    ['minutes', 'pct'].forEach((axis, axisIndex) => {
                        const el = group.querySelector(`input[data-axis="${axis}"]`);
                        if (el) el.value = pair[axisIndex].join(',');
                    });
                });
                const expanded = StrategyUI.expandGraduatedStepRanges(typed, baseText || '', name);
                if (expanded.error) {
                    result.error = expanded.error;
                    return result;
                }
                const refused = this.sweepValueRefusal(name, expanded.values);
                if (refused) {
                    result.error = refused;
                    return result;
                }
                result.payload = { ranges: boxText, base: expanded.base };
                result.count = expanded.values.length;
                result.rangeNote = `Range sweep: ${StrategyUI.parseGraduatedStepRanges(boxText).length} step`
                    + `${StrategyUI.parseGraduatedStepRanges(boxText).length === 1 ? '' : 's'} \u2192 `
                    + `${expanded.values.length} schedule${expanded.values.length === 1 ? '' : 's'}.`;
                return result;
            }
            if (filledGroups.length) {
                // Per-step ranges: one minutes and one % range per step of the
                // base schedule. Each field is "min, max, increment".
                const readGauge = (g, axis) => {
                    const el = g.querySelector(`input[data-axis="${axis}"]`);
                    return el ? el.value.trim() : '';
                };
                let error = null;
                const byIndex = new Map();
                filledGroups.forEach((g) => {
                    const index = Number(g.dataset.step);
                    const values = ['minutes', 'pct'].map((axis) => {
                        const tokens = readGauge(g, axis).split(',').map(s => s.trim()).filter(Boolean);
                        if (tokens.length !== 3) return null;
                        const nums = tokens.map(t => StrategyUI.parseNumberToken(t));
                        if (nums.some(v => v === null)) return null;
                        return nums;
                    });
                    if (values[0] === null || values[1] === null) {
                        if (!error) error = 'Enter a minutes range and a % range per step, each as "min, max, increment".';
                        return;
                    }
                    byIndex.set(index, values);
                });
                stepGroups.forEach((g) => {
                    const errEl = g.querySelector('.sweep-axis-error');
                    if (errEl) errEl.textContent = (filledGroups.includes(g) && error) ? error : '';
                });
                if (error) {
                    result.error = error;
                    return result;
                }
                const stateBase = (this._sweepState[name] && this._sweepState[name].base) || '';
                const boxSteps = StrategyUI.parseSchedule(baseText).steps;
                const baseSteps = boxSteps.length ? boxSteps : StrategyUI.parseSchedule(stateBase).steps;
                // Every step becomes an axis: a swept one with its range, an
                // unfilled one pinned at its base value (one value, so it never
                // varies). Sweep order is the step order, as the backend reads
                // the ranges; the payload carries which steps were swept.
                const pairs = baseSteps.map((_, index) => (byIndex.has(index) ? byIndex.get(index) : null));
                const sweptIndexes = pairs.map((pair, index) => (pair ? index : -1)).filter(i => i >= 0);
                const effectivePairs = pairs.filter(Boolean);
                const baseTextForRanges = baseSteps
                    .map(p => `(${StrategyUI.pyG(p[0])},${StrategyUI.pyG(p[1])})`).join(',');
                const expanded = StrategyUI.expandGraduatedStepRanges(effectivePairs, baseTextForRanges, name, sweptIndexes);
                if (expanded.error) {
                    result.error = expanded.error;
                    return result;
                }
                const refused = this.sweepValueRefusal(name, expanded.values);
                if (refused) {
                    result.error = refused;
                    return result;
                }
                result.payload = {
                    ranges: StrategyUI.graduatedRangesText(effectivePairs),
                    base: expanded.base,
                    swept: sweptIndexes,
                };
                result.count = expanded.values.length;
                result.rangeNote = `Range sweep: ${sweptIndexes.length} step${sweptIndexes.length === 1 ? '' : 's'} \u2192 `
                    + `${expanded.values.length} schedule${expanded.values.length === 1 ? '' : 's'}.`;
                return result;
            }

            const tokens = read('.sweep-values').split(';').map(s => s.trim()).filter(s => s.length > 0);
            if (!tokens.length) {
                result.error = 'List at least one graduated schedule (one schedule per line separated by ";", e.g. "(30,50),(60,25)"), or sweep a range per step, e.g. "([15,60,5],[30,50,5])".';
                return result;
            }
            const unique = [];
            const seen = new Set();
            const repeats = [];
            for (const token of tokens) {
                const parsed = StrategyUI.parseSchedule(token);
                if (parsed.error) {
                    result.error = `"${token}" is not a valid ${name} schedule: ${parsed.error}.`;
                    return result;
                }
                if (!parsed.steps.length) {
                    result.error = `"${token}" is not a ${name} schedule.`;
                    return result;
                }
                const canonical = StrategyUI.canonicalScheduleText(token);
                if (seen.has(canonical)) {
                    repeats.push(token);
                    continue;
                }
                seen.add(canonical);
                unique.push(canonical);
            }
            if (repeats.length) {
                result.repeatNote = `${repeats.join(', ')} ${repeats.length === 1 ? 'repeats a schedule' : 'repeat schedules'} `
                    + 'listed before: counted once, as the backend runs each schedule once.';
            }
            const refused = this.sweepValueRefusal(name, unique);
            if (refused) {
                result.error = refused;
                return result;
            }
            result.payload = { values: unique };
            result.count = unique.length;
            return result;
        }

        const numeric = kind === 'range' || ['number'].includes(def.param_type || 'number');
        const valuesText = read('.sweep-values');
        const checkBounds = (values) => {
            for (const v of values) {
                if (typeof v !== 'number') continue;
                if (def.min_value != null && v < Number(def.min_value)) {
                    return `${v} is below the catalog minimum ${def.min_value}.`;
                }
                if (def.max_value != null && v > Number(def.max_value)) {
                    return `${v} is above the catalog maximum ${def.max_value}.`;
                }
            }
            return null;
        };

        if (valuesText !== '') {
            const tokens = valuesText.split(',').map(s => s.trim()).filter(s => s.length > 0);
            if (!tokens.length) {
                result.error = 'The Values list is empty.';
                return result;
            }
            let values = tokens;
            if (numeric) {
                values = tokens.map(t => StrategyUI.parseNumberToken(t));
                const badIndex = values.findIndex(v => v === null);
                if (badIndex >= 0) {
                    result.error = `"${tokens[badIndex]}" is not a number.`;
                    return result;
                }
            }
            const boundsError = checkBounds(values);
            if (boundsError) {
                result.error = boundsError;
                return result;
            }
            // A value listed twice (1500, 1500.0) is one combination: the
            // backend runs it once, so it is sent and counted once.
            const unique = [];
            const keys = new Set();
            const repeats = [];
            values.forEach((value, i) => {
                const key = typeof value === 'number' ? `n:${value}`
                    : `s:${String(Array.isArray(def.options) ? (StrategyUI.matchOption(def.options, value) ?? value) : value)}`;
                if (keys.has(key)) {
                    repeats.push(tokens[i]);
                    return;
                }
                keys.add(key);
                unique.push(value);
            });
            values = unique;
            if (repeats.length) {
                result.repeatNote = `${repeats.join(', ')} ${repeats.length === 1 ? 'repeats a value' : 'repeat values'} `
                    + 'listed before: counted once, as the backend runs each value once.';
            }
            const nums = values.filter(v => typeof v === 'number');
            if (nums.length) {
                const conflict = this.sweepBoundConflict(name, Math.min(...nums), Math.max(...nums));
                if (conflict && conflict.error) {
                    result.error = conflict.error;
                    return result;
                }
                if (conflict) result.boundNote = conflict.note;
            }
            const refused = this.sweepValueRefusal(name, values);
            if (refused) {
                result.error = refused;
                return result;
            }
            result.payload = { values };
            result.count = values.length;
            return result;
        }

        if (kind === 'time') {
            const valuesText = read('.sweep-values');
            if (valuesText !== '') {
                const tokens = valuesText.split(',').map(s => s.trim()).filter(Boolean);
                if (!tokens.length) {
                    result.error = 'The Values list is empty.';
                    return result;
                }
                const parsed = [];
                for (const tok of tokens) {
                    const m = StrategyUI.parseClockMinutes(tok);
                    if (m == null) {
                        result.error = `"${tok}" is not a valid HH:MM time (EST).`;
                        return result;
                    }
                    if (m < StrategyUI.ENTRY_FIRST_MIN || m > StrategyUI.ENTRY_LAST_START_MIN) {
                        result.error = `"${tok}" is outside 09:31–15:59 EST (latest window end 16:00 EST).`;
                        return result;
                    }
                    parsed.push(StrategyUI.formatClockMinutes(m));
                }
                const unique = [...new Set(parsed)];
                result.payload = { values: unique };
                result.count = unique.length;
                return result;
            }
            const minM = StrategyUI.parseClockMinutes(read('.sweep-min'));
            const maxM = StrategyUI.parseClockMinutes(read('.sweep-max'));
            const incRaw = StrategyUI.parseNumberToken(read('.sweep-increment'));
            if (minM == null || maxM == null || incRaw == null) {
                result.error = 'Enter Min (HH:MM), Max (HH:MM) and Increment (minutes).';
                return result;
            }
            if (minM < StrategyUI.ENTRY_FIRST_MIN || maxM > StrategyUI.ENTRY_LAST_START_MIN) {
                result.error = 'Earliest entry window time must be between 09:31 and 15:59 EST (window end ≤ 16:00 EST).';
                return result;
            }
            if (minM > maxM) {
                result.error = 'Min time must not be after Max time.';
                return result;
            }
            if (!Number.isInteger(incRaw) || incRaw < 1) {
                result.error = 'Increment must be a positive whole number of minutes.';
                return result;
            }
            const expanded = StrategyUI.rangeCount(minM, maxM, incRaw);
            if (expanded.error) {
                result.error = expanded.error;
                return result;
            }
            result.payload = {
                min: StrategyUI.formatClockMinutes(minM),
                max: StrategyUI.formatClockMinutes(maxM),
                increment: incRaw,
            };
            result.count = expanded.count;
            return result;
        }

        if (kind !== 'range') {
            result.error = 'Enter a comma-separated Values list.';
            return result;
        }
        const min = StrategyUI.parseNumberToken(read('.sweep-min'));
        const max = StrategyUI.parseNumberToken(read('.sweep-max'));
        const increment = StrategyUI.parseNumberToken(read('.sweep-increment'));
        if (min === null || max === null || increment === null) {
            result.error = 'Enter Min, Max and Increment (or a Values list).';
            return result;
        }
        const expanded = StrategyUI.rangeCount(min, max, increment);
        if (expanded.error) {
            result.error = expanded.error;
            return result;
        }
        const boundsError = checkBounds([min, expanded.last]);
        if (boundsError) {
            result.error = boundsError;
            return result;
        }
        const conflict = this.sweepBoundConflict(name, Math.min(min, expanded.last), Math.max(min, expanded.last));
        if (conflict && conflict.error) {
            result.error = conflict.error;
            return result;
        }
        if (conflict) result.boundNote = conflict.note;
        const steps = [];
        for (let i = 0; i < expanded.count; i += 1) steps.push(Number((min + i * increment).toPrecision(12)));
        const refused = this.sweepValueRefusal(name, steps);
        if (refused) {
            result.error = refused;
            return result;
        }
        result.payload = { min, max, increment };
        result.count = expanded.count;
        return result;
    }

    /**
     * Read the rendered rows: ranges to send (ticked, valid rows of the
     * selected strategies only, as { param: {min, max, increment} | {values} }),
     * per-row counts, problems, and the grid size the backend will compute.
     */
    collectSweepRanges() {
        const out = { ranges: {}, counts: {}, errors: [], included: 0, total: 0, single: [] };
        const panel = document.getElementById('sweepRanges');
        if (!panel) return out;
        let product = 1;
        panel.querySelectorAll('.sweep-range-row').forEach((row) => {
            const res = this.evaluateSweepRow(row);
            row.classList.toggle('sweep-row-off', !res.include);
            const countEl = row.querySelector('.sweep-count');
            const errEl = row.querySelector('.sweep-row-error');
            if (errEl) errEl.textContent = res.include && res.error ? res.error : '';
            if (countEl) {
                countEl.textContent = res.include
                    ? (res.error ? '!' : `\u00d7 ${res.count.toLocaleString()}`)
                    : '';
            }
            const note = this.sweepRowNote(row, res);
            const noteEl = row.querySelector('.sweep-row-note');
            if (noteEl) {
                noteEl.hidden = !note.text;
                noteEl.classList.toggle('is-single', note.single);
                const text = noteEl.querySelector('.sweep-row-note-text');
                if (text) text.textContent = note.text;
                const apply = noteEl.querySelector('.sweep-apply-catalog');
                if (apply) apply.hidden = !note.offerCatalog;
            }
            row.classList.toggle('sweep-row-single', note.single);
            if (!res.include) return;
            if (note.single) out.single.push(this.paramLabel(res.name));
            out.included += 1;
            if (res.error) {
                out.errors.push(`${this.paramLabel(res.name)}: ${res.error}`);
                return;
            }
            out.ranges[res.name] = res.payload;
            out.counts[res.name] = res.count;
            product *= res.count;
        });
        // Cross-row entry window bounds check: earliest start >= 09:31 EST,
        // latest window end (start + duration) <= 16:00 EST, and scan step <= duration.
        const maxOf = (spec) => {
            if (!spec) return null;
            if (Array.isArray(spec.values) && spec.values.length) {
                const nums = spec.values.map(v => typeof v === 'string' ? StrategyUI.parseClockMinutes(v) : Number(v)).filter(Number.isFinite);
                return nums.length ? Math.max(...nums) : null;
            }
            if (typeof spec.max === 'string') return StrategyUI.parseClockMinutes(spec.max);
            return Number.isFinite(Number(spec.max)) ? Number(spec.max) : null;
        };
        const minOf = (spec) => {
            if (!spec) return null;
            if (Array.isArray(spec.values) && spec.values.length) {
                const nums = spec.values.map(v => typeof v === 'string' ? StrategyUI.parseClockMinutes(v) : Number(v)).filter(Number.isFinite);
                return nums.length ? Math.min(...nums) : null;
            }
            if (typeof spec.min === 'string') return StrategyUI.parseClockMinutes(spec.min);
            return Number.isFinite(Number(spec.min)) ? Number(spec.min) : null;
        };
        const startMax = maxOf(out.ranges.ENTRY_TIME_START);
        const durMax = maxOf(out.ranges.ENTRY_WINDOW_MINUTES);
        if (startMax != null && durMax != null && startMax + durMax > StrategyUI.ENTRY_CLOSE_MIN) {
            out.errors.push(
                `Entry window exceeds 16:00 EST: latest start ${StrategyUI.formatClockMinutes(startMax)} `
                + `+ max duration ${durMax} min = ${StrategyUI.formatClockMinutes(startMax + durMax)} EST. `
                + `Lower Max time or duration so end is ≤ 16:00 EST.`
            );
        }
        const scanMin = minOf(out.ranges.SCAN_INTERVAL_MINUTES);
        if (scanMin != null && durMax != null && scanMin > durMax) {
            out.errors.push(
                `Entry Scan Interval (${scanMin} min) exceeds max Entry Window Duration (${durMax} min).`
            );
        }
        out.total = out.included && !out.errors.length ? product : 0;
        return out;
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

    /** Candidates for budget_pct % of a space (backend budget_from_pct: floor, at least 1, at most the space). */
    static budgetFromPct(size, pct) {
        if (!(size > 0)) return 0;
        if (!Number.isFinite(pct) || pct >= 100) return size;
        return Math.max(1, Math.min(size, Math.floor(size * pct / 100 + 1e-9)));
    }

    /** Mode, budget and the optimizer settings that bound a sweep's backtests, read from the form. */
    sweepSettings() {
        const text = (id) => {
            const el = document.getElementById(id);
            return el ? String(el.value).trim() : '';
        };
        const knob = (id) => {
            const v = text(id) === '' ? NaN : Number(text(id));
            return Number.isFinite(v) && v >= 1 ? Math.floor(v) : null;
        };
        // An invalid budget is reported as such (null), never replaced by 100 %.
        const budget = text('budgetPct') === '' ? NaN : Number(text('budgetPct'));
        return {
            mode: text('sweepMode') || 'grid',
            budgetPct: Number.isFinite(budget) && budget >= 0.1 && budget <= 100 ? budget : null,
            nTrials: knob('optunaTrials'),
            population: knob('gaPopulation'),
            generations: knob('gaGenerations'),
            nsgaPopulation: knob('optunaPopulation'),
        };
    }

    /** The population the backend sizes for a genetic / NSGA-II search that sets none (params.default_population). */
    static defaultPopulation(budget) {
        return Math.max(2, Math.min(50, Math.floor(budget / 4)));
    }

    /**
     * The backtests a sweep will run, planned as the backend plans them
     * (OptimizerManager._budget). Each selected strategy searches the ticked
     * rows it defines (its search space is the product of their counts). Grid
     * evaluates budget_pct of that space; optuna / pareto n_trials (else
     * budget_pct); genetic budget_pct, capped at population x generations
     * when both are set, and with generations alone at generations x the
     * population the backend sizes from that budget (autoPopulation). The
     * backend caps the sum over the strategies at MAX_TRIAL_BUDGET, whatever
     * the space size, and refuses a population-based search (pareto NSGA-II,
     * genetic) whose budget is below 2 x population while the space is larger
     * than the budget. ``uncapped`` is a strategy's budget before the genetic
     * caps.
     */
    planSweep(sweep = this.collectSweepRanges(), settings = this.sweepSettings()) {
        const counts = sweep.counts || {};
        const strategies = this.getSelectedStrategies().map((strategy) => {
            const params = strategy.parameters || {};
            const names = Object.keys(counts).filter(n => Object.prototype.hasOwnProperty.call(params, n));
            const space = names.length ? names.reduce((acc, n) => acc * counts[n], 1) : 0;
            let budget;
            if ((settings.mode === 'optuna' || settings.mode === 'pareto') && settings.nTrials) {
                budget = Math.min(space, settings.nTrials);
            } else {
                budget = StrategyUI.budgetFromPct(space, settings.budgetPct);
            }
            const uncapped = budget;
            let autoPopulation = null;
            if (settings.mode === 'genetic' && settings.generations) {
                if (settings.population) {
                    budget = Math.min(budget, settings.population * settings.generations);
                } else if (budget > 0) {
                    // The search stops after `generations` of the population sized from the budget.
                    autoPopulation = Math.min(StrategyUI.defaultPopulation(budget), budget);
                    budget = Math.min(budget, autoPopulation * settings.generations);
                }
            }
            return { strategy, names, space, budget, uncapped, autoPopulation };
        });
        const total = strategies.reduce((acc, p) => acc + p.budget, 0);
        // backend OptimizerManager._budget: a population needs 2 x its size in trials.
        const population = settings.mode === 'pareto' ? settings.nsgaPopulation
            : (settings.mode === 'genetic' ? settings.population : null);
        const tooSmall = population
            ? strategies.filter(p => p.names.length && p.budget < 2 * population && p.budget < p.space)
                .map(p => Object.assign(p, { needed: Math.min(2 * population, p.space) }))
            : [];
        return {
            settings,
            strategies,
            total,
            idle: strategies.filter(p => !p.names.length),
            overCap: total > StrategyUI.MAX_TRIAL_BUDGET,
            population,
            tooSmall,
        };
    }

    /** Why the planned backtests exceed the backend cap, with what to change (null when within it). */
    sweepBudgetProblem(plan) {
        const { mode } = plan.settings;
        if (!plan.overCap && plan.tooSmall && plan.tooSmall.length) {
            const search = mode === 'pareto' ? 'NSGA-II (pareto)' : 'The genetic search';
            const needs = [...new Set(plan.tooSmall.map(p => p.needed))];
            const need = needs.length === 1 ? needs[0].toLocaleString()
                : `${Math.min(...needs).toLocaleString()}\u2013${Math.max(...needs).toLocaleString()}`;
            const rows = plan.tooSmall.map(p => `${p.strategy.name || p.strategy.strategy_id}: `
                + `${p.budget.toLocaleString()} of ${p.space.toLocaleString()} (needs ${p.needed.toLocaleString()})`);
            let fix = 'Raise the budget or lower the population size.';
            if (mode === 'pareto') {
                fix = 'Raise Trials (or the budget) or lower the population size.';
            } else if (plan.settings.generations && plan.settings.generations < 2) {
                // population x 1 generation is always below 2 x population: only more
                // generations help, plus a larger budget when that is short too (backend
                // OptimizerManager._budget, loc genetic_params.generations).
                const short = plan.tooSmall.some(p => p.uncapped < 2 * plan.population);
                fix = 'Set generations to at least 2 (generation 1 is only a random sample; breeding starts in '
                    + `generation 2)${short ? ', and raise the budget or lower the population size' : ''}.`;
            }
            return `${search} needs at least ${need} trials per strategy (the smaller of 2 \u00d7 population = `
                + `${(2 * plan.population).toLocaleString()} and the strategy's search space); the backend refuses it `
                + `with fewer. Trials planned of the search space: ${rows.join('; ')}. ${fix}`;
        }
        if (!plan.overCap) return null;
        const levers = ['lower the budget'];
        if (mode === 'optuna' || mode === 'pareto') levers.push('set fewer Trials');
        if (mode === 'genetic') levers.push('set population size \u00d7 generations');
        levers.push('narrow the ranges');
        const n = plan.strategies.length;
        return `This sweep would run ${plan.total.toLocaleString()} backtests over ${n} strateg${n === 1 ? 'y' : 'ies'}; `
            + `the backend allows at most ${StrategyUI.MAX_TRIAL_BUDGET.toLocaleString()} per sweep. `
            + `To fit, ${levers.join(', ')} or select fewer strategies.`;
    }

    /** Why the backend would refuse the plan's idle strategies (null when none): the preview and Start say the same. */
    idleProblem(plan) {
        if (!plan || !plan.idle || !plan.idle.length) return null;
        return `${plan.idle.map(p => p.strategy.name || p.strategy.strategy_id).join(', ')} `
            + `define${plan.idle.length === 1 ? 's' : ''} none of the ticked parameters; the backend `
            + 'refuses such a strategy, so deselect it or tick one of its parameters.';
    }

    updateTotalCombinations() {
        this.refreshSweepUnitChips();
        const display = document.getElementById('totalCombinations');
        const planEl = document.getElementById('sweepPlan');
        const sweep = this.collectSweepRanges();
        // The search space as the backend counts it (POST /api/sweeps
        // search_space): each strategy's own space, summed over the strategies.
        const valid = sweep.included && !sweep.errors.length;
        const plan = valid ? this.planSweep(sweep) : null;
        const space = plan ? plan.strategies.reduce((acc, p) => acc + p.space, 0) : 0;
        if (display) {
            display.textContent = sweep.errors.length ? '\u2014' : space.toLocaleString();
        }
        if (!planEl) return;

        planEl.classList.remove('hint-error', 'hint-warn');
        planEl.removeAttribute('aria-busy');
        const selected = this.selectedIds.size;
        const block = (text) => {
            planEl.textContent = text;
            planEl.classList.add('hint-error');
        };
        if (sweep.errors.length) return block(sweep.errors.join('\n'));
        const form = typeof sweepForm !== 'undefined' && sweepForm.form ? sweepForm : null;
        // Budget and concurrency: the same rules as Start; an invalid budget is
        // never planned as 100 %.
        const budgetProblem = form ? form.budgetProblem() : null;
        if (budgetProblem) return block(`${budgetProblem} The plan needs a valid budget.`);
        const concurrencyProblem = form ? form.concurrencyProblem() : null;
        if (concurrencyProblem) return block(concurrencyProblem);
        // Optimizer settings are checked as they are typed (the fields show
        // their own message too); Start would refuse them.
        const knobErrors = form ? form.knobs().errors : [];
        if (knobErrors.length) return block(`Optimizer settings:\n${knobErrors.join('\n')}`);
        const objectiveProblems = form ? form.objectiveProblems() : [];
        if (objectiveProblems.length) return block(`Objectives: ${objectiveProblems.join(' ')}`);
        if (!sweep.included) {
            planEl.textContent = selected
                ? 'Tick the parameters to sweep. Unticked rows are not sent.'
                : 'Select strategies, then tick the parameters to sweep.';
            return;
        }
        const problem = this.sweepBudgetProblem(plan);
        if (problem) return block(problem);
        const { mode, budgetPct, nTrials, population, generations } = plan.settings;
        let basis = `at ${budgetPct}% budget`;
        if ((mode === 'optuna' || mode === 'pareto') && nTrials) basis = `with ${nTrials.toLocaleString()} trial${nTrials === 1 ? '' : 's'}`;
        if (mode === 'genetic' && population && generations) {
            basis += ` (capped at population ${population} \u00d7 ${generations} generations = `
                + `${(population * generations).toLocaleString()})`;
        } else if (mode === 'genetic' && generations) {
            const autos = [...new Set(plan.strategies.map(p => p.autoPopulation).filter(Boolean))];
            const gens = `${generations} generation${generations === 1 ? '' : 's'}`;
            if (autos.length === 1) {
                basis += ` (capped at the auto population ${autos[0]} \u00d7 ${gens} = `
                    + `${(autos[0] * generations).toLocaleString()})`;
            } else if (autos.length > 1) {
                basis += ` (capped at ${gens} of a population sized from each strategy's budget)`;
            }
        }
        const active = plan.strategies.filter(p => p.names.length);
        const budgets = active.map(p => p.budget);
        const lo = budgets.length ? Math.min(...budgets) : 0;
        const hi = budgets.length ? Math.max(...budgets) : 0;
        const per = lo === hi ? hi.toLocaleString() : `${lo.toLocaleString()}\u2013${hi.toLocaleString()}`;
        const verb = mode === 'grid' ? '' : 'up to ';
        const spaces = active.map(p => p.space);
        const sLo = spaces.length ? Math.min(...spaces) : 0;
        const sHi = spaces.length ? Math.max(...spaces) : 0;
        const each = sLo === sHi ? sHi.toLocaleString() : `${sLo.toLocaleString()}\u2013${sHi.toLocaleString()}`;
        const over = active.length > 1 ? ` over ${active.length} strategies (${each} each)` : '';
        let text = `${space.toLocaleString()} combination${space === 1 ? '' : 's'}${over}; ${basis} ${verb}`
            + `${per} backtest${hi === 1 ? '' : 's'} per strategy, ${verb}${plan.total.toLocaleString()} in total `
            + `(limit ${StrategyUI.MAX_TRIAL_BUDGET.toLocaleString()}).`;
        if (active.some(p => p.space !== sweep.total) && active.length > 1) {
            text += ' Each strategy sweeps only the ticked parameters it defines.';
        }
        const rank = { warn: 1, error: 2 };
        let level = null;
        const raise = (l) => { if (!level || rank[l] > rank[level]) level = l; };
        if (sweep.single.length) {
            text += `\nNot varied (1 value each): ${sweep.single.join(', ')}. Widen their ranges or untick them.`;
            raise('warn');
        }
        const overwrite = document.getElementById('overwriteExisting');
        const server = this.serverPlanFor(form, plan ? plan.total : 0);
        if (server && server.pending) {
            // Large plans take seconds: say that the cache is being checked
            // (the counts above are the form's own estimate meanwhile).
            if (this._planEndpoint === true) {
                text += '\nBackend plan: checking the cache\u2026';
                planEl.setAttribute('aria-busy', 'true');
            }
        } else if (server && server.result) {
            const r = server.result;
            const counts = StrategyUI.cachePlanText(r);
            if (counts) {
                text += `\nBackend plan: ${counts.text}.`;
                if (counts.problem) {
                    text += ` ${counts.problem}`;
                    raise('error');
                } else if (counts.note) {
                    text += ` ${counts.note}`;
                    raise('warn');
                } else if (counts.refused) {
                    // Some combinations fail the definition check: worth a look.
                    raise('warn');
                }
            }
            // Cached runs from an earlier day cover fewer sessions (the cache
            // does not look at the window): said once, in the form's words.
            const stale = StrategyUI.staleCacheText(r.stale_cache);
            if (stale && !(overwrite && overwrite.checked)) {
                text += `\n${stale}`;
                raise('warn');
            }
            const warnings = (r.warnings || []).filter(w => !(stale && r.window_warning && w === r.window_warning));
            StrategyUI.planWarnings(warnings, { strategies: (r.strategies || []).length })
                .forEach((w) => { text += `\n${w}`; });
            if (r.latest_window && typeof latestWindows !== 'undefined'
                && (r.latest_window.data_source === 'live' || r.latest_window.data_source === 'mock')) {
                latestWindows.store(r.latest_window.data_source, r.latest_window);
            }
        } else if (server && server.refused) {
            text += `\nThe backend refuses this sweep: ${form ? form.errorText(server.refused) : server.refused.message}`;
            raise('error');
        } else if (server && server.error) {
            text += `\nThe backend plan could not be computed (${server.error.message || 'no answer'}); `
                + 'the counts above are the form\'s own estimate. It is asked again on the next change.';
        }
        if (overwrite && !overwrite.checked) {
            text += '\nCombinations already backtested with the same code are reused from the cache (counted as '
                + '"Skipped (cached)"), not run again; tick "Overwrite existing runs" to re-run them.';
        } else if (overwrite) {
            text += '\nOverwrite is on: every combination is backtested again, cached results included.';
        }
        const idle = this.idleProblem(plan);
        if (idle) {
            text += `\n${idle}`;
            raise('error');
        }
        if (level) planEl.classList.add(level === 'error' ? 'hint-error' : 'hint-warn');
        planEl.textContent = text;
    }

    /**
     * The cache counts of a backend plan (POST /api/sweeps/plan, or the
     * launch answer of POST /api/sweeps) in words: exact for a grid, the
     * guaranteed bounds for the adaptive modes (null exact counts). The
     * planned combinations that neither reuse the cache nor run a new
     * backtest are named too: refused by the definition check (the backend
     * records them as failed without a backtest) or repeating a combination
     * an earlier selected strategy runs. ``rows`` are the per-strategy plan
     * rows (invalid / duplicates); without them (the launch answer) the rest
     * of an exact plan is named as either. Returns {text, problem, note,
     * fresh, cached, refused, repeats} (``problem``: nothing would be
     * backtested or reused, every combination is refused; ``note``: no new
     * backtest would run) or null when the answer has no cache counts.
     */
    static cachePlanText(r, rows = r && r.strategies) {
        if (!r) return null;
        const num = v => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));
        const n = v => v.toLocaleString();
        const s = v => (v === 1 ? '' : 's');
        const total = num(r.total);
        const list = Array.isArray(rows) ? rows.filter(Boolean) : [];
        // A sum over the rows, null when a row does not know its value.
        const sum = key => (list.length && list.every(row => num(row[key]) !== null)
            ? list.reduce((acc, row) => acc + num(row[key]), 0) : null);
        const refusedText = k => `${n(k)} refused by the definition check (recorded as failed, not backtested)`;
        const repeatText = k => `${n(k)} repeat${k === 1 ? 's' : ''} a combination an earlier selected strategy runs (its result is reused)`;
        const fresh = num(r.new_total);
        const cached = num(r.cached_total);
        let parts;
        let refused = sum('invalid');
        let repeats = sum('duplicates');
        let newHi;
        let cachedHi;
        if (fresh !== null && cached !== null) {
            parts = [`${n(fresh)} new backtest${s(fresh)}`, `${n(cached)} reused from the cache`];
            if (refused === null && repeats === null && total !== null && total - fresh - cached > 0) {
                // The launch answer has no split: the rest is one or the other.
                const rest = total - fresh - cached;
                parts.push(`${n(rest)} refused by the definition check or repeating another selected strategy's `
                    + 'combination (no backtest)');
                refused = rest;
                repeats = 0;
            } else {
                if (refused) parts.push(refusedText(refused));
                if (repeats) parts.push(repeatText(repeats));
            }
            newHi = fresh;
            cachedHi = cached;
        } else {
            const [nLo, nHi, cLo, cHi] = [r.new_min_total, r.new_max_total, r.cached_min_total, r.cached_max_total].map(num);
            if (nLo === null || nHi === null || cLo === null || cHi === null) return null;
            const span = (a, b) => (a === b ? n(a) : `${n(a)} to ${n(b)}`);
            parts = [`${span(nLo, nHi)} new backtest${s(nHi)}`, `${span(cLo, cHi)} reused from the cache`];
            if (refused) parts.push(refusedText(refused));
            if (repeats) parts.push(repeatText(repeats));
            parts[parts.length - 1] += ' (the search picks its combinations as it runs, so only these bounds are '
                + 'known before it starts)';
            newHi = nHi;
            cachedHi = cHi;
        }
        const out = { text: parts.join(', '), problem: null, note: null, fresh: newHi, cached: cachedHi, refused, repeats };
        if (newHi !== 0 || !(total === null || total > 0)) return out;
        if (cachedHi === 0 && !repeats) {
            out.problem = 'Nothing would be backtested: every planned combination is refused by the definition '
                + 'check, so the sweep would only record failed runs. Change the swept values (or the strategy) so '
                + 'that they fit its other settings.';
        } else if (cachedHi > 0 && !refused && !repeats) {
            out.note = 'No new backtests would run: every planned combination is already cached.';
        } else {
            const why = [cachedHi > 0 ? `${n(cachedHi)} ${cachedHi === 1 ? 'is' : 'are'} already cached` : '',
                refused ? `${n(refused)} ${refused === 1 ? 'is' : 'are'} refused by the definition check` : '',
                repeats ? `${n(repeats)} repeat${repeats === 1 ? 's' : ''} another selected strategy's combination` : '']
                .filter(Boolean);
            out.note = `No new backtests would run: ${why.join(', ')}.`;
        }
        return out;
    }

    /**
     * A backend plan warning in user words, or null when the form already
     * says it (overwrite, the adaptive bounds, a single strategy's refused /
     * repeated count, which the counts line gives). The backend words its
     * warnings with API field names (sweep_mode, overwrite_existing,
     * optuna_params.timeout_s, 'cached' / 'new', cached_min..cached_max);
     * the known ones are reworded, anything else loses its API names.
     */
    static planWarning(text, { strategies = 0 } = {}) {
        const t = String(text ?? '').trim();
        if (!t) return null;
        const n = v => Number(v).toLocaleString();
        const count = (v, one, many = `${one}s`) => `${n(v)} ${Number(v) === 1 ? one : many}`;
        const single = strategies <= 1;
        let m;
        if (/^overwrite_existing is on\b/.test(t)) return null;
        if (/^sweep_mode '\w+' chooses its candidates from earlier results\b/.test(t)) return null;
        if ((m = /^Strategy '(.+)': (\d+) planned candidate\(s\) are refused by the definition validator\b/.exec(t))) {
            return single ? null : `"${m[1]}": ${count(m[2], 'planned combination')} ${m[2] === '1' ? 'is' : 'are'} `
                + 'refused by the definition check (recorded as failed, not backtested).';
        }
        if ((m = /^Strategy '(.+)': (\d+) planned candidate\(s\) repeat a candidate an earlier strategy\b/.exec(t))) {
            return single ? null : `"${m[1]}": ${count(m[2], 'planned combination')} ${m[2] === '1' ? 'repeats' : 'repeat'} `
                + 'one an earlier selected strategy runs; its result is reused without a new backtest.';
        }
        if ((m = /^Strategy '(.+)': (\d+) of its (\d+) search-space candidates are refused by the definition validator\b/.exec(t))) {
            return `"${m[1]}": ${n(m[2])} of its ${count(m[3], 'combination')} ${m[2] === '1' ? 'is' : 'are'} refused by `
                + 'the definition check; a trial that picks one is recorded as failed without a backtest.';
        }
        if ((m = /^Strategy '(.+)': its search space \((\d+) candidates\) is too large to check against the cache before the run \(preview limit (\d+) candidates\)/.exec(t))) {
            return `"${m[1]}": its ${count(m[2], 'combination')} are too many to check against the cache before the run `
                + `(the check stops at ${n(m[3])}); the most it can reuse is its number of stored completed runs.`;
        }
        if ((m = /^Strategy '(.+)': the genetic search stops after (\d+) generation\(s\) of (\d+) \(population_size sized from the budget\), so it runs (\d+) of the (\d+) trials the budget allows\.?$/.exec(t))) {
            return `"${m[1]}": the genetic search stops after ${count(m[2], 'generation')} of ${n(m[3])} (population `
                + `sized from the budget), so it runs ${n(m[4])} of the ${count(m[5], 'trial')} the budget allows.`;
        }
        if (/^optuna_params\.timeout_s may end\b/.test(t)) {
            return 'The time limit (Timeout) may end a strategy\'s search before all its planned trials run; the lower '
                + 'bounds allow for that.';
        }
        if ((m = /^(\d+) sweep\(s\) are queued or running; results they store before this sweep starts can turn 'new' candidates into cache hits\.?$/.exec(t))) {
            const one = m[1] === '1';
            return `${count(m[1], 'other sweep')} ${one ? 'is' : 'are'} queued or running: results ${one ? 'it stores' : 'they store'} `
                + 'before this one starts can turn some of the new backtests into cache hits.';
        }
        if (/\bbefore the newest platform window ending\b|\bno recorded backtest window\b/.test(t)) {
            // The stale-cache warning (window_warning) without its stale_cache
            // numbers: the same words with readable dates.
            const day = d => (typeof windowFmt !== 'undefined' ? windowFmt.date(d) : d);
            return t.replace(/\b\d{4}-\d{2}-\d{2}\b/g, day)
                .replace(/\bnewest platform window\b/g, 'newest backtest window')
                .replace(/\btick Overwrite\b/g, 'tick "Overwrite existing runs"');
        }
        return StrategyUI.plainApiWords(StrategyUI.userWarning(t));
    }

    /** planWarning of every backend plan warning; dropped and identical ones are left out. */
    static planWarnings(list, options = {}) {
        return [...new Set((list || []).map(w => StrategyUI.planWarning(w, options)).filter(Boolean))];
    }

    /**
     * The plan's ``stale_cache`` in the form's words, or null: cached runs the
     * sweep would reuse that end before the newest backtest window seen (the
     * cache matches the code, not the window, so their metrics leave out the
     * later sessions). ``exact`` false (adaptive modes): an upper bound.
     */
    static staleCacheText(s) {
        if (!s || typeof s !== 'object') return null;
        const count = Number(s.runs) || 0;
        const unknown = Number(s.unknown_window_runs) || 0;
        if (count <= 0 && unknown <= 0) return null;
        const day = d => (typeof windowFmt !== 'undefined' ? windowFmt.date(d) : String(d ?? '\u2014'));
        const newest = day(s.latest_window_to);
        const bound = s.exact === false;
        const runs = k => `${bound ? 'up to ' : ''}${k.toLocaleString()} cached run${k === 1 ? '' : 's'}`
            + `${bound ? ' this sweep may reuse' : ''}`;
        const parts = [];
        if (count > 0) {
            const lo = s.window_to_min || s.window_to_max;
            const hi = s.window_to_max || s.window_to_min;
            const when = lo === hi ? `on ${day(lo)}` : `between ${day(lo)} and ${day(hi)}`;
            parts.push(`${runs(count)} end${count === 1 && !bound ? 's' : ''} ${when}, before the newest window `
                + `(${newest}), so ${count === 1 && !bound ? 'its' : 'their'} metrics leave out the later sessions.`);
        }
        if (unknown > 0) {
            parts.push(`${runs(unknown)} ${unknown === 1 && !bound ? 'has' : 'have'} no recorded backtest window `
                + `and may end before ${newest}.`);
        }
        const total = count + unknown;
        const text = parts.join(' ');
        return `Older backtest window: ${text.charAt(0).toUpperCase()}${text.slice(1)} Tick "Overwrite existing runs" `
            + `to re-run ${total === 1 && !bound ? 'it' : 'them'} over the full history.`;
    }

    /** API field names of a sweep message in the form's words ("overwrite_existing" -> "Overwrite existing runs"). */
    static plainApiWords(text) {
        const words = {
            'optuna_params.timeout_s': 'the time limit (Timeout)',
            'optuna_params.n_trials': 'Trials',
            'genetic_params.population_size': 'Population size',
            'genetic_params.generations': 'Generations',
            overwrite_existing: '"Overwrite existing runs"',
            sweep_mode: 'the sweep mode',
            budget_pct: 'Budget %',
            n_trials: 'Trials',
            timeout_s: 'the time limit (Timeout)',
            population_size: 'Population size',
            grid_params: 'the swept parameters',
            strategy_ids: 'the selected strategies',
            cached_min_total: 'the fewest cached',
            cached_max_total: 'the most cached',
            new_min_total: 'the fewest new',
            new_max_total: 'the most new',
            cached_total: 'the cached count',
            new_total: 'the new count',
            cached_in_space: 'the cached combinations of the search space',
        };
        let out = String(text ?? '');
        out = out.replace(/\b(cached|new)_min\.\.\1_max\b/g, (m, kind) => `the ${kind} range`);
        out = out.replace(/\b[a-z]+(?:_[a-z]+)+(?:\.[a-z]+(?:_[a-z]+)*)?\b/g, m => words[m] || m);
        out = out.replace(/'(cached|new|invalid|duplicates)'/g, '$1');
        out = out.replace(/\bcandidate(s?)\b/g, 'combination$1');
        return out;
    }

    /**
     * Why Start must not send this body, from the backend plan of exactly
     * it (null when fine or unknown): every planned combination would be
     * refused by the definition check, so the sweep could only fail.
     */
    serverPlanProblem(payload) {
        if (!payload || !this._serverPlan || !this._serverPlan.result) return null;
        const body = Object.assign({}, payload);
        delete body.name;
        if (this._serverPlan.key !== JSON.stringify(body)) return null;
        const counts = StrategyUI.cachePlanText(this._serverPlan.result);
        return counts && counts.problem ? counts.problem : null;
    }

    /** The backend plan of exactly this launch body (its per-strategy rows), else null. */
    serverPlanOf(payload) {
        if (!payload || !this._serverPlan || !this._serverPlan.result) return null;
        const body = Object.assign({}, payload);
        delete body.name;
        return this._serverPlan.key === JSON.stringify(body) ? this._serverPlan.result : null;
    }

    /** A plan older than PLAN_REFRESH_MS (sweeps may have stored results since). */
    serverPlanIsOld() {
        return !!(this._serverPlan && this._serverPlan.at && Date.now() - this._serverPlan.at > StrategyUI.PLAN_REFRESH_MS);
    }

    /**
     * Forget the backend plan and cancel any request in flight: the cache it
     * counted changed without the form changing. The plan is asked again.
     */
    invalidateServerPlan() {
        clearTimeout(this._planTimer);
        if (this._planAbort) this._planAbort.abort();
        this._planAbort = null;
        this._planSeq = (this._planSeq || 0) + 1;
        this._planPending = null;
        this._serverPlan = null;
        this.updateTotalCombinations();
    }

    /** The backend plan is asked again after this long while sweeps run or the tab was hidden. */
    static PLAN_REFRESH_MS = 20000;

    /** A plan request that failed (not a refusal) is asked again on the next change after this long. */
    static PLAN_RETRY_MS = 5000;

    /**
     * The backend's own plan of the current form (POST /api/sweeps/plan:
     * cached vs new backtests), fetched debounced. Returns the answer for
     * exactly this body ({result} / {refused: the 422} / {error}), {pending}
     * while it is asked, else null. A newer body cancels the older request
     * (AbortController); an older answer is dropped. A backend without the
     * endpoint (404 / 405, or absent from its schema) is remembered and the
     * local estimate stays, silently. A failure other than a refusal is not
     * kept: the next change after PLAN_RETRY_MS asks again.
     */
    serverPlanFor(form, size = 0) {
        if (!form || this._planEndpoint === false || typeof api === 'undefined' || !api.planSweep) return null;
        const { errors, payload } = form.buildPayload({ forPlan: true });
        if (errors.length || !payload) return null;
        const body = Object.assign({}, payload);
        delete body.name;
        const key = JSON.stringify(body);
        const known = this._serverPlan;
        if (known && known.key === key && (known.result || known.refused || Date.now() < known.retryAt)) return known;
        if (this._planPending && this._planPending.key === key) return this._planPending;
        clearTimeout(this._planTimer);
        if (this._planAbort) this._planAbort.abort();
        this._planAbort = null;
        const seq = (this._planSeq = (this._planSeq || 0) + 1);
        const pending = { key, pending: true };
        this._planPending = pending;
        this._planTimer = setTimeout(async () => {
            const controller = typeof AbortController === 'function' ? new AbortController() : null;
            this._planAbort = controller;
            const settle = (record) => {
                if (seq !== this._planSeq) return;
                if (this._planAbort === controller) this._planAbort = null;
                if (this._planPending === pending) this._planPending = null;
                if (record) this._serverPlan = record;
                this.updateTotalCombinations();
            };
            try {
                if (this._planEndpoint === undefined) {
                    const served = await api.hasEndpoint('/api/sweeps/plan', 'post');
                    // null: the schema could not be read (a transient error is
                    // never remembered); the plan request itself then decides.
                    if (this._planEndpoint === undefined && served !== null) this._planEndpoint = !!served;
                }
                // Checked again here: an earlier request may have found the
                // endpoint missing while this one was waiting.
                if (this._planEndpoint === false) return settle(null);
                if (seq !== this._planSeq) return null;
                const result = await api.planSweep(Object.assign({ name: payload.name }, body),
                    controller ? { signal: controller.signal } : {});
                if (seq !== this._planSeq) return null;
                this._planEndpoint = true;
                return settle({ key, result, at: Date.now() });
            } catch (error) {
                if (seq !== this._planSeq || (error && error.name === 'AbortError')) return null;
                if (error && (error.status === 404 || error.status === 405)) {
                    this._planEndpoint = false;
                    return settle(null);
                }
                // A refusal holds for this body (the library changing asks again).
                if (error && error.status === 422) return settle({ key, result: null, refused: error, at: Date.now() });
                return settle({ key, result: null, error, at: Date.now(), retryAt: Date.now() + StrategyUI.PLAN_RETRY_MS });
            }
        }, StrategyUI.planDelay(size));
        return pending;
    }

    /**
     * The pause before the plan of a changed form is asked: longer for a
     * large sweep, whose plan takes the backend seconds (it checks every
     * candidate against the cache), so typing a values list does not queue
     * one heavy plan per keystroke.
     */
    static planDelay(size) {
        const n = Number(size) || 0;
        if (n > 2000) return 1500;
        if (n > 300) return 900;
        return 400;
    }
}

const strategyUI = new StrategyUI();