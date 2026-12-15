/**
 * Alert modal management - replaces browser alert() calls
 */

const alertModal = {
    init() {
        const modal = document.getElementById('alertModal');
        document.getElementById('closeAlertModal').addEventListener('click', () => {
            modal.style.display = 'none';
        });
        document.getElementById('alertOkBtn').addEventListener('click', () => {
            modal.style.display = 'none';
        });

        const confirmModal = document.getElementById('confirmModal');
        document.getElementById('closeConfirmModal').addEventListener('click', () => {
            confirmModal.style.display = 'none';
            if (this._resolve) { this._resolve(false); this._resolve = null; }
        });
        document.getElementById('confirmCancelBtn').addEventListener('click', () => {
            confirmModal.style.display = 'none';
            if (this._resolve) { this._resolve(false); this._resolve = null; }
        });
        document.getElementById('confirmOkBtn').addEventListener('click', () => {
            confirmModal.style.display = 'none';
            if (this._resolve) { this._resolve(true); this._resolve = null; }
        });
    },

    show(title, message) {
        const modal = document.getElementById('alertModal');
        document.getElementById('alertTitle').textContent = title || 'Message';
        document.getElementById('alertMessage').textContent = message || '';
        modal.style.display = 'block';
    },

    async confirm(title, message) {
        const modal = document.getElementById('confirmModal');
        document.getElementById('confirmTitle').textContent = title || 'Confirm';
        document.getElementById('confirmMessage').textContent = message || '';
        return new Promise((resolve) => {
            this._resolve = resolve;
            modal.style.display = 'block';
        });
    }
};
