/**
 * Modal dialogs: one shared behaviour for every .modal on the page
 * (dialog semantics, focus moved in and restored, Tab kept inside, Esc and
 * backdrop close, background scroll locked), plus the alert / confirm
 * dialogs that replace window.alert() and window.confirm().
 */

const modalManager = {
    _stack: [],
    _installed: false,

    FOCUSABLE: 'a[href], button, input, select, textarea, [tabindex]:not([tabindex="-1"])',

    install() {
        if (this._installed) return;
        this._installed = true;
        document.addEventListener('keydown', (e) => this._onKeydown(e), true);
        // Focus that escapes the top dialog (e.g. a click on the page behind a
        // modal opened without a backdrop) is pulled back into it.
        document.addEventListener('focusin', (e) => {
            const top = this.top();
            if (top && !top.el.contains(e.target)) this._focusInto(top.el);
        });
        document.querySelectorAll('.modal').forEach((m) => this.prepare(m));
    },

    _resolve(modal) {
        return typeof modal === 'string' ? document.getElementById(modal) : modal;
    },

    /** ARIA wiring and backdrop handling, once per modal. */
    prepare(modal) {
        modal = this._resolve(modal);
        if (!modal || modal.dataset.modalReady) return;
        modal.dataset.modalReady = '1';
        modal.setAttribute('aria-hidden', modal.style.display === 'block' ? 'false' : 'true');
        const content = modal.querySelector('.modal-content');
        if (content) {
            if (!content.getAttribute('role')) content.setAttribute('role', 'dialog');
            content.setAttribute('aria-modal', 'true');
            const title = modal.querySelector('.modal-header h3');
            if (title) {
                if (!title.id) title.id = `${modal.id}Title`;
                content.setAttribute('aria-labelledby', title.id);
            }
            content.tabIndex = -1;
        }
        modal.querySelectorAll('.modal-close').forEach((btn) => {
            if (!btn.getAttribute('aria-label')) btn.setAttribute('aria-label', 'Close dialog');
            if (!btn.getAttribute('type')) btn.setAttribute('type', 'button');
        });
        // Only a click that starts and ends on the backdrop closes the dialog,
        // so a text selection dragged out of the content does not.
        // A press on the backdrop does not move focus (it would drop to <body>),
        // so a dialog that keeps itself open, or asks first, keeps its focus.
        let downOnBackdrop = false;
        modal.addEventListener('mousedown', (e) => {
            downOnBackdrop = e.target === modal;
            if (downOnBackdrop) e.preventDefault();
        });
        modal.addEventListener('click', (e) => {
            if (e.target === modal && downOnBackdrop) this.requestClose(modal, 'backdrop');
            downOnBackdrop = false;
        });
    },

    /**
     * Show a modal. ``onRequestClose(reason)`` replaces the default close for
     * Esc / backdrop / the close button (e.g. to ask about unsaved edits).
     * ``initialFocus`` is a selector or element inside the modal.
     * ``returnFocus`` is where the focus goes when it closes (default: the
     * element that had it before, e.g. the first invalid field of a form).
     */
    open(modal, { onRequestClose = null, initialFocus = null, returnFocus = null } = {}) {
        modal = this._resolve(modal);
        if (!modal) return;
        this.install();
        this.prepare(modal);
        const index = this._stack.findIndex(x => x.el === modal);
        const previous = index >= 0 ? this._stack.splice(index, 1)[0] : null;
        const active = document.activeElement;
        this._stack.push({
            el: modal,
            onRequestClose,
            returnFocus: returnFocus || (previous ? previous.returnFocus : (modal.contains(active) ? null : active)),
            // A field named by the caller (the one to fix) is also scrolled into view.
            revealReturn: returnFocus ? true : !!(previous && previous.revealReturn),
        });
        modal.style.display = 'block';
        modal.setAttribute('aria-hidden', 'false');
        document.body.classList.add('modal-open');
        const target = typeof initialFocus === 'string' ? modal.querySelector(initialFocus) : initialFocus;
        this._focusInto(modal, target);
    },

    /** Hide a modal and give focus back to what had it before. */
    close(modal) {
        modal = this._resolve(modal);
        if (!modal) return;
        const index = this._stack.findIndex(x => x.el === modal);
        const wasTop = index >= 0 && index === this._stack.length - 1;
        const entry = index >= 0 ? this._stack.splice(index, 1)[0] : null;
        modal.style.display = 'none';
        modal.setAttribute('aria-hidden', 'true');
        this._prune();
        if (!this._stack.length) document.body.classList.remove('modal-open');
        if (wasTop) {
            const top = this.top();
            const back = entry && entry.returnFocus;
            if (back && document.contains(back) && typeof back.focus === 'function'
                && (!top || top.el.contains(back))) {
                back.focus({ preventScroll: true });
                if (entry.revealReturn && typeof back.scrollIntoView === 'function') {
                    back.scrollIntoView({ block: 'center' });
                }
            } else if (top) {
                this._focusInto(top.el);
            }
        }
    },

    isOpen(modal) {
        modal = this._resolve(modal);
        return !!modal && modal.style.display === 'block';
    },

    requestClose(modal, reason = 'close') {
        modal = this._resolve(modal);
        const entry = this._stack.find(x => x.el === modal);
        if (entry && entry.onRequestClose) {
            entry.onRequestClose(reason);
            return;
        }
        this.close(modal);
    },

    /** Entries whose modal was hidden by other code are dropped. */
    _prune() {
        this._stack = this._stack.filter(x => x.el.style.display !== 'none' && document.contains(x.el));
    },

    top() {
        this._prune();
        return this._stack[this._stack.length - 1] || null;
    },

    focusables(modal) {
        return [...modal.querySelectorAll(this.FOCUSABLE)].filter(el =>
            !el.disabled && el.type !== 'hidden' && !el.closest('[hidden]')
            && el.getClientRects().length > 0 && el.tabIndex !== -1);
    },

    _focusInto(modal, target = null) {
        const content = modal.querySelector('.modal-content') || modal;
        const el = target || this.focusables(modal).find(x => !x.classList.contains('modal-close'))
            || this.focusables(modal)[0] || content;
        if (el && typeof el.focus === 'function') el.focus({ preventScroll: true });
    },

    _onKeydown(e) {
        const top = this.top();
        if (!top) return;
        if (e.key === 'Escape') {
            e.preventDefault();
            e.stopPropagation();
            this.requestClose(top.el, 'escape');
            return;
        }
        if (e.key !== 'Tab') return;
        const items = this.focusables(top.el);
        if (!items.length) {
            e.preventDefault();
            return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        const active = document.activeElement;
        if (!top.el.contains(active)) {
            e.preventDefault();
            first.focus();
        } else if (e.shiftKey && (active === first || !items.includes(active))) {
            e.preventDefault();
            last.focus();
        } else if (!e.shiftKey && active === last) {
            e.preventDefault();
            first.focus();
        }
    },
};

const alertModal = {
    _resolve: null,

    init() {
        modalManager.install();
        const modal = document.getElementById('alertModal');
        const closeAlert = () => modalManager.close(modal);
        document.getElementById('closeAlertModal').addEventListener('click', closeAlert);
        document.getElementById('alertOkBtn').addEventListener('click', closeAlert);

        const confirmModal = document.getElementById('confirmModal');
        const answer = (value) => {
            modalManager.close(confirmModal);
            const resolve = this._resolve;
            this._resolve = null;
            if (resolve) resolve(value);
        };
        this._answer = answer;
        document.getElementById('closeConfirmModal').addEventListener('click', () => answer(false));
        document.getElementById('confirmCancelBtn').addEventListener('click', () => answer(false));
        document.getElementById('confirmOkBtn').addEventListener('click', () => answer(true));

        // Close buttons of the other dialogs go through requestClose, so a
        // dialog with unsaved state can intercept them like Esc.
        document.querySelectorAll('.modal').forEach((m) => {
            if (m === modal || m === confirmModal) return;
            m.querySelectorAll('.modal-close').forEach((btn) => {
                btn.addEventListener('click', () => modalManager.requestClose(m, 'close-button'));
            });
        });
    },

    /** ``returnFocus``: the element to focus once OK closes the alert (e.g. the field to fix). */
    show(title, message, { returnFocus = null } = {}) {
        const modal = document.getElementById('alertModal');
        document.getElementById('alertTitle').textContent = title || 'Message';
        const body = document.getElementById('alertMessage');
        body.classList.remove('alert-structured');
        body.textContent = message || '';
        modalManager.open(modal, { initialFocus: '#alertOkBtn', returnFocus });
    },

    /**
     * Show built DOM content (sections, lists, <details>) instead of plain
     * text. The node is inserted as is: build it with textContent only.
     */
    showContent(title, node) {
        const modal = document.getElementById('alertModal');
        document.getElementById('alertTitle').textContent = title || 'Message';
        const body = document.getElementById('alertMessage');
        body.classList.add('alert-structured');
        body.replaceChildren(node);
        modalManager.open(modal, { initialFocus: '#alertOkBtn' });
    },

    /**
     * Ask a yes/no question. ``danger``: the OK button is styled as a
     * destructive action and Cancel gets the initial focus.
     */
    async confirm(title, message, { danger = false, okLabel = 'OK', cancelLabel = 'Cancel' } = {}) {
        const modal = document.getElementById('confirmModal');
        document.getElementById('confirmTitle').textContent = title || 'Confirm';
        document.getElementById('confirmMessage').textContent = message || '';
        const ok = document.getElementById('confirmOkBtn');
        const cancel = document.getElementById('confirmCancelBtn');
        ok.textContent = okLabel;
        cancel.textContent = cancelLabel;
        ok.className = `btn ${danger ? 'btn-danger' : 'btn-primary'}`;
        cancel.className = 'btn btn-secondary';
        // A question still pending is answered "no" before the new one opens.
        if (this._resolve) {
            const pending = this._resolve;
            this._resolve = null;
            pending(false);
        }
        return new Promise((resolve) => {
            this._resolve = resolve;
            modalManager.open(modal, {
                initialFocus: danger ? cancel : ok,
                onRequestClose: () => this._answer(false),
            });
        });
    },
};
