/**
 * Sweep Builder strategy picker: a modal checklist for choosing the
 * strategies a sweep runs.
 *
 * - Edits are STAGED: the modal works on a copy of strategyUI.selectedIds.
 *   Apply commits it through strategyUI.commitSelection(); Cancel, Esc, the
 *   backdrop and the close button discard it. Esc in the search box clears
 *   its text first; a backdrop click with unapplied edits asks first.
 * - Bulk buttons with nothing to do are aria-disabled (still focusable), so
 *   pressing one from the keyboard never drops focus out of the dialog.
 * - Search, filter chips and "Show selected only" change what is shown,
 *   never what is selected (Apply commits hidden selected rows too).
 * - Chip counts are faceted: each one says how many rows its value would
 *   show with the search, "Show selected only" and the other groups' chips
 *   (OR within a group, AND across groups). Unpressed chips at 0 are
 *   aria-disabled, so dead ends show before they are clicked.
 * - The chip groups sit behind a "Filters" disclosure (open by default when
 *   the window is tall enough) so the list keeps most of the dialog height.
 * - A row click toggles it; shift-click (or Shift+Space) sets the range from
 *   the last clicked row to this one, over the visible rows only. Inside the
 *   list a single checkbox is in the Tab order; the arrow keys, Home/End and
 *   PageUp/PageDown move between rows and Space toggles.
 * - Every strategy string goes into the DOM through textContent.
 *
 * Markup lives in index.html (#strategyPickerModal); dialog behaviour (focus
 * in and back, Tab trap, Esc / backdrop) comes from modalManager.
 */

class StrategyPicker {
    static SEARCH_DEBOUNCE_MS = 120;
    static PAGE_STEP = 10;
    /** Below this window height the filter chips start collapsed (until the user toggles them). */
    static FILTERS_OPEN_MIN_HEIGHT = 900;
    static FILTERS_PREF_KEY = 'strategyPicker.filtersOpen';

    /** Filter chip groups: OR within a group, AND across groups. */
    static CHIP_GROUPS = [
        { key: 'model', label: 'Entry model', value: m => m.modelKey, text: m => m.modelLabel },
        { key: 'structure', label: 'Structure', value: m => m.structureKey, text: m => m.structureLabel },
        { key: 'tag', label: 'Tag', value: m => m.tag, text: m => m.tagName },
    ];

    static SORT_KEYS = {
        name: m => m.name,
        model: m => m.modelLabel,
        structure: m => m.structureLabel,
    };

    static compareText(a, b) {
        return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
    }

    /** Sort selection metas by {key, dir}; ties fall back to name, then strategy_id. */
    static sortMetas(metas, sort) {
        const key = StrategyPicker.SORT_KEYS[sort && sort.key] ? sort.key : 'name';
        const pick = StrategyPicker.SORT_KEYS[key];
        const sign = sort && sort.dir === 'desc' ? -1 : 1;
        return metas.slice().sort((a, b) => {
            const primary = StrategyPicker.compareText(pick(a), pick(b));
            if (primary) return sign * primary;
            return StrategyPicker.compareText(a.name, b.name)
                || StrategyPicker.compareText(a.strategyId, b.strategyId);
        });
    }

    /**
     * An identifier as text nodes with a <wbr> after each "_", so a long
     * strategy_id wraps at its word boundaries instead of mid-word.
     */
    static breakableId(text) {
        const frag = document.createDocumentFragment();
        String(text).split(/(?<=_)/).forEach((part, i) => {
            if (i) frag.appendChild(document.createElement('wbr'));
            frag.appendChild(document.createTextNode(part));
        });
        return frag;
    }

    /** The remembered Filters open/closed choice (null when the user never toggled it). */
    static loadFiltersPref() {
        try {
            const v = window.localStorage.getItem(StrategyPicker.FILTERS_PREF_KEY);
            return v === 'true' ? true : (v === 'false' ? false : null);
        } catch (e) {
            return null;
        }
    }

    static saveFiltersPref(open) {
        try {
            window.localStorage.setItem(StrategyPicker.FILTERS_PREF_KEY, String(!!open));
        } catch (e) {
            // Storage may be unavailable (private mode); the choice then lasts for this page only.
        }
    }

    static plural(n, one, many) {
        return `${n} ${n === 1 ? one : many}`;
    }

    constructor(owner) {
        this.owner = owner;                 // StrategyUI: strategies, selectedIds, labels
        this.sort = { key: 'name', dir: 'asc' };
        this.staged = new Set();
        this.query = '';
        this.chips = { model: new Set(), structure: new Set(), tag: new Set() };
        this.chipEls = new Map();           // "group\0value" -> {chip, count, text, group, value}
        this.selectedOnly = false;
        this._selectedOnlyIds = new Set();  // snapshot: unticking a row keeps it until the next filter change
        this.filtersOpen = StrategyPicker.loadFiltersPref();  // the user's choice; null = by window height
        this.anchorId = null;               // last clicked row (shift-click ranges)
        this.focusId = null;                // the row whose checkbox is in the Tab order
        this.rows = new Map();              // id -> {tr, box, meta}
        this.metas = [];                    // sorted
        this.visible = [];                  // ids of the shown rows, in display order
        this._emptyKind = null;
        this._searchTimer = null;
        this._wired = false;
        this._rowSeq = 0;
    }

    el(id) {
        return document.getElementById(id);
    }

    get modal() {
        return this.el('strategyPickerModal');
    }

    isOpen() {
        return typeof modalManager !== 'undefined' && modalManager.isOpen(this.modal);
    }

    static chipKey(group, value) {
        return `${group}\u0000${value}`;
    }

    // ----- Wiring -----

    wire() {
        if (this._wired || !this.modal) return;
        this._wired = true;

        const search = this.el('pickerSearch');
        search.addEventListener('input', () => {
            clearTimeout(this._searchTimer);
            this._searchTimer = setTimeout(() => {
                this.query = search.value.trim().toLowerCase();
                this.applyFilters();
            }, StrategyPicker.SEARCH_DEBOUNCE_MS);
        });
        // ArrowDown from the search box goes to the list's current row.
        search.addEventListener('keydown', (e) => {
            if (e.key !== 'ArrowDown' || !this.visible.length) return;
            e.preventDefault();
            this.focusRow(this.focusId || this.visible[0], true);
        });

        this.el('pickerSelectedOnly').addEventListener('change', (e) => {
            this.selectedOnly = e.target.checked;
            this.applyFilters();
        });
        this.el('pickerFiltersToggle').addEventListener('click', () => {
            this.filtersOpen = !this.filtersExpanded();
            StrategyPicker.saveFiltersPref(this.filtersOpen);
            this.setFiltersOpen(this.filtersOpen);
        });
        this.el('pickerResetFilters').addEventListener('click', () => this.resetFilters(true));
        // Bulk buttons with nothing to do are aria-disabled, not disabled: a
        // disabled button drops keyboard focus to <body> the moment its own
        // click makes it unavailable. Activation is ignored while aria-disabled.
        const bulk = (id, run) => this.el(id).addEventListener('click', (e) => {
            if (e.currentTarget.getAttribute('aria-disabled') === 'true') return;
            run();
        });
        bulk('pickerSelectVisible', () => this.setMany(this.visible, true));
        bulk('pickerClearVisible', () => this.setMany(this.visible, false));
        bulk('pickerClearAll', () => this.setMany([...this.staged], false));
        this.el('pickerCancel').addEventListener('click', () => this.cancel());
        this.el('pickerApply').addEventListener('click', () => this.apply());

        this.el('pickerChips').addEventListener('click', (e) => {
            const chip = e.target.closest('button.chip');
            if (!chip || chip.getAttribute('aria-disabled') === 'true') return;
            const set = this.chips[chip.dataset.group];
            if (!set) return;
            const value = chip.dataset.value;
            if (set.has(value)) set.delete(value);
            else set.add(value);
            chip.setAttribute('aria-pressed', String(set.has(value)));
            this.applyFilters();
        });

        // Empty-state actions ("Reset filters", "Open Strategy Library").
        this.el('pickerEmpty').addEventListener('click', (e) => {
            const btn = e.target.closest('button[data-action]');
            if (!btn) return;
            if (btn.dataset.action === 'reset') this.resetFilters(true);
            else if (btn.dataset.action === 'library') this.goToLibrary();
        });

        this.modal.querySelectorAll('.picker-table thead button.th-sort').forEach((btn) => {
            btn.addEventListener('click', () => {
                const key = btn.dataset.sort;
                this.sort = this.sort.key === key
                    ? { key, dir: this.sort.dir === 'asc' ? 'desc' : 'asc' }
                    : { key, dir: 'asc' };
                this.applySort();
                this.applyFilters({ keepSnapshot: true });
            });
        });

        const body = this.el('pickerTableBody');
        // Shift-click would otherwise select the text between the two rows.
        body.addEventListener('mousedown', (e) => {
            if (e.shiftKey && e.target.closest('tr[data-id]')) e.preventDefault();
        });
        body.addEventListener('click', (e) => this.onRowClick(e));
        body.addEventListener('keydown', (e) => this.onRowKeydown(e));
        // However a checkbox got focus, it becomes the list's Tab stop.
        body.addEventListener('focusin', (e) => {
            const tr = e.target.classList.contains('picker-check') ? e.target.closest('tr[data-id]') : null;
            if (tr && tr.dataset.id !== this.focusId) this.focusRow(tr.dataset.id, false);
        });
    }

    // ----- Open / close -----

    /** Open with a staged copy of the committed selection; filters start cleared. */
    open() {
        this.wire();
        if (!this.modal) return;
        this.staged = new Set(this.owner.selectedIds);
        this.anchorId = null;
        this.focusId = null;
        this.resetFilters(false);
        this.build();
        this.setFiltersOpen(this.filtersOpen ?? window.innerHeight >= StrategyPicker.FILTERS_OPEN_MIN_HEIGHT);
        modalManager.open(this.modal, {
            initialFocus: this.metas.length ? '#pickerSearch' : '#pickerEmpty button',
            onRequestClose: reason => this.requestClose(reason),
        });
        const scroller = this.el('pickerListArea');
        if (scroller) scroller.scrollTop = 0;
    }

    /**
     * Esc, a backdrop click or the x. Esc in a search box that has text
     * clears the text first (as in any search field); a second Esc closes.
     * A backdrop click with unapplied edits asks before discarding them.
     */
    requestClose(reason) {
        const search = this.el('pickerSearch');
        if (reason === 'escape' && search && document.activeElement === search && search.value) {
            this.clearSearch();
            return;
        }
        if (reason === 'backdrop' && this.isDirty()) {
            this.confirmDiscard();
            return;
        }
        this.cancel();
    }

    /** True when the staged selection differs from the committed one. */
    isDirty() {
        const committed = this.owner.selectedIds;
        return this.staged.size !== committed.size || [...this.staged].some(id => !committed.has(id));
    }

    clearSearch() {
        clearTimeout(this._searchTimer);
        this.el('pickerSearch').value = '';
        this.query = '';
        this.applyFilters();
    }

    async confirmDiscard() {
        if (this._confirming) return;
        this._confirming = true;
        let discard = false;
        try {
            discard = await alertModal.confirm('Discard changes?',
                `You have not applied your changes to the selection (${StrategyPicker.plural(this.staged.size,
                    'strategy', 'strategies')} ticked). Close the picker without applying them?`,
                { danger: true, okLabel: 'Discard changes', cancelLabel: 'Keep editing' });
        } finally {
            this._confirming = false;
        }
        if (discard && this.isOpen()) this.cancel();
    }

    /** Commit the staged selection to the sweep card. */
    apply() {
        this.owner.commitSelection(this.staged);
        this.close();
    }

    /** Discard the staged edits. */
    cancel() {
        this.close();
        // The card follows the picker's sort order, which Cancel keeps.
        this.owner.renderSelectedStrategies();
    }

    close() {
        clearTimeout(this._searchTimer);
        modalManager.close(this.modal);
        // The opener may be hidden or gone after Apply.
        const active = document.activeElement;
        if (!active || active === document.body || this.modal.contains(active)
            || !active.getClientRects().length) {
            const fallback = this.el('chooseStrategiesBtn');
            if (fallback) fallback.focus({ preventScroll: true });
        }
    }

    /** "Open Strategy Library" from the empty library state. */
    goToLibrary() {
        this.cancel();
        this.owner.goToStrategyLibrary();
    }

    /**
     * The library reloaded while the picker is open: drop staged ids that no
     * longer exist and rebuild. Rebuilding replaces the rows and chips, so
     * focus goes back to the same row (or chip), else to the search box.
     */
    refresh() {
        const active = document.activeElement;
        const hadFocus = !!active && this.modal.contains(active);
        const tr = active && active.classList.contains('picker-check') ? active.closest('tr[data-id]') : null;
        const rowId = tr ? tr.dataset.id : null;
        const chipKey = active && active.matches('button.chip')
            ? StrategyPicker.chipKey(active.dataset.group, active.dataset.value) : null;
        const scroller = this.el('pickerListArea');
        const scrollTop = scroller ? scroller.scrollTop : 0;

        const valid = new Set(this.owner.strategies.map(s => s.id));
        this.staged = new Set([...this.staged].filter(id => valid.has(id)));
        this.build();
        if (scroller) scroller.scrollTop = scrollTop;

        if (!hadFocus || (active.isConnected && document.activeElement === active)) return;
        const chip = chipKey && this.chipEls.get(chipKey);
        if (rowId && this.visible.includes(rowId)) {
            this.focusRow(rowId, true);
        } else if (chip && chip.chip.getClientRects().length) {
            chip.chip.focus({ preventScroll: true });
        } else {
            const search = this.el('pickerSearch');
            const target = search && search.getClientRects().length ? search : this.el('pickerEmpty').querySelector('button');
            if (target) target.focus({ preventScroll: true });
            else modalManager._focusInto(this.modal);
        }
    }

    // ----- Building -----

    build() {
        this.metas = StrategyPicker.sortMetas(this.owner.strategies.map(s => this.owner.selectionMeta(s)), this.sort);
        this.buildChips();
        this.buildRows();
        this.updateSortHeaders();
        // With an empty library there is nothing to search, filter, bulk-select
        // or apply: "Open Strategy Library" is the one primary action, and the
        // footer offers only Close.
        const empty = !this.metas.length;
        this.el('pickerToolbar').hidden = empty;
        this.el('pickerHelp').hidden = empty;
        this.el('pickerApply').hidden = empty;
        this.el('pickerCancel').textContent = empty ? 'Close' : 'Cancel';
        this.el('pickerStatus').closest('.picker-status-line').hidden = empty;
        // Just the message and its button: a short dialog, not a tall empty one.
        this.modal.querySelector('.modal-picker').classList.toggle('is-empty-library', empty);
        // "Select visible (N)" keeps one width: an invisible copy holds the
        // widest count (all digits are equally wide in tabular figures).
        const sizer = this.el('pickerSelectVisibleSizer');
        if (sizer) sizer.textContent = `Select visible (${'0'.repeat(String(this.metas.length).length)})`;
        this._emptyKind = null;
        this.applyFilters();
    }

    buildChips() {
        const host = this.el('pickerChips');
        host.replaceChildren();
        this.chipEls.clear();
        StrategyPicker.CHIP_GROUPS.forEach((group) => {
            const counts = new Map();
            this.metas.forEach((m) => {
                const value = group.value(m);
                const entry = counts.get(value) || { value, text: group.text(m), count: 0 };
                entry.count += 1;
                counts.set(value, entry);
            });
            // Drop chips for values no longer present, then skip groups that cannot narrow anything.
            const chosen = this.chips[group.key];
            [...chosen].forEach((v) => { if (!counts.has(v)) chosen.delete(v); });
            if (counts.size < 2) return;

            const wrap = document.createElement('div');
            wrap.className = 'chip-group';
            wrap.setAttribute('role', 'group');
            const label = document.createElement('span');
            label.className = 'chip-group-label';
            label.id = `pickerChipGroup-${group.key}`;
            label.textContent = group.label;
            wrap.setAttribute('aria-labelledby', label.id);
            const list = document.createElement('div');
            list.className = 'chip-group-chips';
            wrap.append(label, list);

            const entries = [...counts.values()].sort((a, b) => StrategyPicker.compareText(a.text, b.text));
            // Chips carry the same label as the rows and the library (no
            // shortened variant that reads as a different structure).
            const short = entries.map(e => e.text);
            entries.forEach((entry, i) => {
                const chip = document.createElement('button');
                chip.type = 'button';
                chip.className = 'chip';
                chip.dataset.group = group.key;
                chip.dataset.value = entry.value;
                chip.title = entry.text;
                chip.setAttribute('aria-pressed', String(chosen.has(entry.value)));
                const text = document.createElement('span');
                text.className = 'chip-label';
                text.textContent = short[i];
                const count = document.createElement('span');
                count.className = 'chip-count';
                // Faceted counts never exceed the library total, so reserving
                // its digits keeps the chip's width fixed as the counts change.
                count.style.minWidth = `${String(entry.count).length}ch`;
                count.textContent = String(entry.count);
                chip.append(text, count);
                list.appendChild(chip);
                this.chipEls.set(StrategyPicker.chipKey(group.key, entry.value),
                    { chip, count, text: entry.text, group: group.key, value: entry.value });
            });
            host.appendChild(wrap);
        });
        const any = host.children.length > 0;
        host.hidden = !any;
        this.el('pickerFiltersToggle').hidden = !any;
        if (!any) this.el('pickerFilters').hidden = true;
    }

    buildRows() {
        const body = this.el('pickerTableBody');
        body.replaceChildren();
        this.rows.clear();
        this.metas.forEach((meta) => {
            this._rowSeq += 1;
            const nameId = `pickerRowName-${this._rowSeq}`;
            const idId = `pickerRowId-${this._rowSeq}`;
            const tr = document.createElement('tr');
            tr.dataset.id = meta.id;

            const checkCell = document.createElement('td');
            checkCell.className = 'col-check';
            const box = document.createElement('input');
            box.type = 'checkbox';
            box.className = 'picker-check';
            box.tabIndex = -1;
            box.setAttribute('aria-labelledby', nameId);
            box.setAttribute('aria-describedby', idId);
            checkCell.appendChild(box);

            // Name (full, wrapping) with the strategy_id as a muted second line.
            const nameCell = document.createElement('td');
            nameCell.className = 'col-name';
            const name = document.createElement('span');
            name.className = 'picker-name';
            name.id = nameId;
            name.textContent = meta.name;
            const code = document.createElement('code');
            code.className = 'picker-id';
            code.id = idId;
            code.appendChild(StrategyPicker.breakableId(meta.strategyId));
            // The unsupported count rides on the id line, so the row keeps two lines.
            const idLine = document.createElement('span');
            idLine.className = 'picker-id-line';
            idLine.appendChild(code);
            const strategy = (this.owner.strategies || []).find(s => s.id === meta.id);
            const unsupported = strategy && typeof this.owner.unsupportedChip === 'function'
                ? this.owner.unsupportedChip(strategy) : null;
            if (unsupported) idLine.appendChild(unsupported);
            nameCell.append(name, idLine);

            const modelCell = document.createElement('td');
            modelCell.className = 'col-model';
            modelCell.textContent = meta.modelLabel;

            const structureCell = document.createElement('td');
            structureCell.className = 'col-structure';
            structureCell.textContent = meta.structureLabel;

            const tagCell = document.createElement('td');
            tagCell.className = 'col-tag';
            tagCell.appendChild(this.owner.tagBadge(meta));

            tr.append(checkCell, nameCell, modelCell, structureCell, tagCell);
            body.appendChild(tr);
            const row = { tr, box, meta };
            this.rows.set(meta.id, row);
            this.paintRow(row);
        });
    }

    paintRow(row) {
        const on = this.staged.has(row.meta.id);
        row.box.checked = on;
        row.tr.classList.toggle('is-selected', on);
    }

    // ----- Filters disclosure -----

    filtersExpanded() {
        return this.el('pickerFiltersToggle').getAttribute('aria-expanded') === 'true';
    }

    setFiltersOpen(open) {
        const toggle = this.el('pickerFiltersToggle');
        const show = !!open && !toggle.hidden;
        toggle.setAttribute('aria-expanded', String(show));
        this.el('pickerFilters').hidden = !show;
    }

    // ----- Sorting -----

    applySort() {
        this.metas = StrategyPicker.sortMetas(this.metas, this.sort);
        const body = this.el('pickerTableBody');
        this.metas.forEach((m) => {
            const row = this.rows.get(m.id);
            if (row) body.appendChild(row.tr);
        });
        this.updateSortHeaders();
    }

    updateSortHeaders() {
        this.modal.querySelectorAll('.picker-table thead th[data-sort-col]').forEach((th) => {
            const active = th.dataset.sortCol === this.sort.key;
            th.setAttribute('aria-sort', active ? (this.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
            const arrow = th.querySelector('.sort-arrow');
            if (!arrow) return;
            // Inactive sortable columns show a faint up/down arrow so they read as sortable.
            arrow.textContent = active ? (this.sort.dir === 'asc' ? '\u25b2' : '\u25bc') : '\u2195';
            arrow.classList.toggle('is-idle', !active);
        });
    }

    // ----- Filtering -----

    chipsActive() {
        return Object.values(this.chips).reduce((n, s) => n + s.size, 0);
    }

    filtersActive() {
        return !!this.query || this.selectedOnly || this.chipsActive() > 0;
    }

    resetFilters(apply) {
        clearTimeout(this._searchTimer);
        this.query = '';
        this.selectedOnly = false;
        Object.values(this.chips).forEach(s => s.clear());
        const search = this.el('pickerSearch');
        if (search) search.value = '';
        const only = this.el('pickerSelectedOnly');
        if (only) only.checked = false;
        if (!apply) return;
        this.el('pickerChips').querySelectorAll('button.chip').forEach(c => c.setAttribute('aria-pressed', 'false'));
        this.applyFilters();
        // The Reset button hides itself; keep keyboard focus in the dialog.
        if (search) search.focus({ preventScroll: true });
    }

    /** Search and "Show selected only" (the filters that are not chip groups). */
    matchesBase(meta) {
        if (this.query && !meta.haystack.includes(this.query)) return false;
        if (this.selectedOnly && !this._selectedOnlyIds.has(meta.id)) return false;
        return true;
    }

    /** The chip groups ``meta`` fails (a group with no pressed chip never fails). */
    failingGroups(meta) {
        return StrategyPicker.CHIP_GROUPS.filter((group) => {
            const chosen = this.chips[group.key];
            return chosen.size > 0 && !chosen.has(group.value(meta));
        });
    }

    matches(meta) {
        return this.matchesBase(meta) && this.failingGroups(meta).length === 0;
    }

    /**
     * Show the rows that pass every filter. ``keepSnapshot`` (sorting) keeps
     * the rows "Show selected only" listed even if they were unticked since.
     */
    applyFilters({ keepSnapshot = false } = {}) {
        if (!keepSnapshot) this._selectedOnlyIds = new Set(this.staged);
        this.visible = [];
        this.metas.forEach((meta) => {
            const row = this.rows.get(meta.id);
            if (!row) return;
            const show = this.matches(meta);
            row.tr.hidden = !show;
            if (show) this.visible.push(meta.id);
        });
        if (this.anchorId && !this.visible.includes(this.anchorId)) this.anchorId = null;
        this.updateRovingFocus();
        this.updateEmptyState();
        this.updateChipCounts();
        this.el('pickerResetFilters').hidden = !this.filtersActive();
        this.updateStatus();
    }

    updateEmptyState() {
        const empty = this.el('pickerEmpty');
        const table = this.modal.querySelector('.picker-table');
        const kind = !this.metas.length ? 'library' : (!this.visible.length ? 'filters' : null);
        if (kind !== this._emptyKind) {
            this._emptyKind = kind;
            const text = document.createElement('p');
            const action = document.createElement('button');
            action.type = 'button';
            action.className = 'btn btn-sm';
            if (kind === 'library') {
                text.textContent = 'No strategies yet \u2014 build one in the Strategy Library';
                action.dataset.action = 'library';
                action.textContent = 'Open Strategy Library';
                action.classList.add('btn-primary');
                empty.replaceChildren(text, action);
            } else if (kind === 'filters') {
                text.textContent = 'No strategies match these filters';
                action.dataset.action = 'reset';
                action.textContent = 'Reset filters';
                empty.replaceChildren(text, action);
            } else {
                empty.replaceChildren();
            }
        }
        empty.hidden = !kind;
        table.hidden = !!kind;
    }

    /**
     * Faceted chip counts: the rows each chip's value would show given the
     * search, "Show selected only" and the other groups' pressed chips.
     */
    updateChipCounts() {
        const facet = new Map();
        const bump = (group, meta) => {
            const key = StrategyPicker.chipKey(group.key, group.value(meta));
            facet.set(key, (facet.get(key) || 0) + 1);
        };
        this.metas.forEach((meta) => {
            if (!this.matchesBase(meta)) return;
            const failing = this.failingGroups(meta);
            if (failing.length === 0) StrategyPicker.CHIP_GROUPS.forEach(g => bump(g, meta));
            else if (failing.length === 1) bump(failing[0], meta);
        });
        this.chipEls.forEach((entry, key) => {
            const n = facet.get(key) || 0;
            entry.count.textContent = String(n);
            const pressed = this.chips[entry.group].has(entry.value);
            // A pressed chip always stays clickable, so it can be released.
            if (n === 0 && !pressed) entry.chip.setAttribute('aria-disabled', 'true');
            else entry.chip.removeAttribute('aria-disabled');
            entry.chip.setAttribute('aria-label',
                `${entry.text}, ${StrategyPicker.plural(n, 'matching strategy', 'matching strategies')}`);
        });

        const active = this.chipsActive();
        const badge = this.el('pickerFiltersCount');
        if (badge) {
            // The badge keeps its slot when there is nothing to count, so the
            // toggle (and the toolbar after it) never changes width.
            badge.classList.toggle('is-zero', !active);
            badge.textContent = String(active);
        }
        const toggle = this.el('pickerFiltersToggle');
        toggle.setAttribute('aria-label', active
            ? `Filters, ${StrategyPicker.plural(active, 'chip', 'chips')} active` : 'Filters');
    }

    // ----- Selection -----

    set(id, on) {
        const row = this.rows.get(id);
        if (on && row) this.staged.add(id);
        else if (!on) this.staged.delete(id);
        if (row) this.paintRow(row);
    }

    setMany(ids, on) {
        ids.forEach(id => this.set(id, on));
        this.updateStatus();
    }

    onRowClick(e) {
        const tr = e.target.closest('tr[data-id]');
        if (!tr) return;
        const id = tr.dataset.id;
        const row = this.rows.get(id);
        if (!row) return;
        // A click on the checkbox (or Space on it) has already toggled it.
        const next = e.target === row.box ? row.box.checked : !this.staged.has(id);
        const from = e.shiftKey && this.anchorId && this.anchorId !== id ? this.visible.indexOf(this.anchorId) : -1;
        const to = this.visible.indexOf(id);
        if (from >= 0 && to >= 0) {
            const [lo, hi] = from < to ? [from, to] : [to, from];
            this.visible.slice(lo, hi + 1).forEach(rid => this.set(rid, next));
        } else {
            this.set(id, next);
        }
        this.anchorId = id;
        this.focusRow(id, true);
        this.updateStatus();
    }

    onRowKeydown(e) {
        const tr = e.target.closest('tr[data-id]');
        if (!tr || e.altKey || e.ctrlKey || e.metaKey) return;
        const index = this.visible.indexOf(tr.dataset.id);
        if (index < 0) return;
        const last = this.visible.length - 1;
        const step = StrategyPicker.PAGE_STEP;
        const target = {
            ArrowDown: index + 1,
            ArrowUp: index - 1,
            Home: 0,
            End: last,
            PageDown: index + step,
            PageUp: index - step,
        }[e.key];
        if (target === undefined) return;
        e.preventDefault();
        this.focusRow(this.visible[Math.max(0, Math.min(last, target))], true);
    }

    /** Make ``id`` the row in the Tab order (roving tabindex) and optionally focus it. */
    focusRow(id, focus) {
        const prev = this.rows.get(this.focusId);
        if (prev) prev.box.tabIndex = -1;
        const row = this.rows.get(id);
        if (!row) {
            this.focusId = null;
            return;
        }
        this.focusId = id;
        row.box.tabIndex = 0;
        if (focus) {
            row.box.focus({ preventScroll: true });
            row.tr.scrollIntoView({ block: 'nearest' });
        }
    }

    updateRovingFocus() {
        if (this.focusId && this.visible.includes(this.focusId)) {
            this.focusRow(this.focusId, false);
        } else {
            this.focusRow(this.visible[0] || null, false);
        }
    }

    updateStatus() {
        const selected = this.staged.size;
        const shown = this.visible.length;
        const total = this.metas.length;
        this.el('pickerStatus').textContent = `${selected} selected \u00b7 ${shown} shown of ${total}`;
        this.el('pickerApply').textContent = `Apply (${selected})`;
        const label = this.el('pickerSelectVisibleLabel');
        if (label) label.textContent = `Select visible (${shown})`;
        StrategyPicker.setUnavailable(this.el('pickerSelectVisible'), !this.visible.some(id => !this.staged.has(id)));
        StrategyPicker.setUnavailable(this.el('pickerClearVisible'), !this.visible.some(id => this.staged.has(id)));
        StrategyPicker.setUnavailable(this.el('pickerClearAll'), selected === 0);
    }

    /** aria-disabled (still focusable, clicks ignored) rather than disabled. */
    static setUnavailable(btn, off) {
        if (!btn) return;
        if (off) btn.setAttribute('aria-disabled', 'true');
        else btn.removeAttribute('aria-disabled');
    }
}
