/**
 * Queue management UI
 */

class QueueUI {
    constructor() {
        this.sweeps = [];
        this.refreshInterval = null;
    }

    async init() {
        // Load initial sweeps
        await this.loadSweeps();

        // Button handlers
        document.getElementById('pauseBtn').addEventListener('click', () => {
            this.controlAllSweeps('pause');
        });

        document.getElementById('resumeBtn').addEventListener('click', () => {
            this.controlAllSweeps('resume');
        });

        document.getElementById('cancelBtn').addEventListener('click', () => {
            this.controlAllSweeps('cancel');
        });

        const deleteAllBtn = document.getElementById('deleteAllSweepsBtn');
        if (deleteAllBtn) {
            deleteAllBtn.addEventListener('click', () => this.deleteAllCompleted());
        }

        // Auto-refresh every 5 seconds
        this.refreshInterval = setInterval(() => {
            this.loadSweeps();
        }, 5000);
    }

    async loadSweeps() {
        try {
            this.sweeps = await api.listSweeps();
            this.renderSweeps();
            this.updateStats();
        } catch (error) {
            console.error('Failed to load sweeps:', error);
        }
    }

    escape(value) {
        const str = String(value == null ? '' : value);
        return str.replace(/[&<>"']/g, (c) => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    }

    renderSweeps() {
        const container = document.getElementById('sweepList');
        container.innerHTML = '';

        this.sweeps.forEach(sweep => {
            const card = document.createElement('div');
            card.className = 'strategy-card';
            
            const statusClass = `status-${sweep.status}`;
            
            const total = sweep.total_combinations || 0;
            const done = (sweep.completed_count || 0) +
                (sweep.skipped_count || 0) +
                (sweep.failed_count || 0);
            const pct = total > 0 ? Math.round((done / total) * 100) : (sweep.status === 'completed' ? 100 : 0);
            const showErrors = sweep.status === 'failed' || (sweep.failed_count || 0) > 0;

            card.innerHTML = `
                <h4>${this.escape(sweep.name)}</h4>
                <p>Mode: ${this.escape(sweep.sweep_mode)} | Status: <span class="status-badge ${statusClass}">${this.escape(sweep.status)}</span></p>
                <div class="sweep-progress"><div class="sweep-progress-bar" style="width:${pct}%"></div></div>
                <p>Progress: <strong>${done}/${total}</strong> processed (${pct}%)</p>
                <p>Skipped: ${sweep.skipped_count || 0} | Failed: ${sweep.failed_count || 0}</p>
                ${showErrors ? `<p class="queue-error">This sweep has failures. Open <em>Results</em> and filter by this batch to see each run's error message.</p>` : ''}
                ${sweep.error_message ? `<p class="queue-error">Sweep error: ${this.escape(sweep.error_message)}</p>` : ''}
                <div class="queue-controls">
                    ${sweep.status === 'running' ? `<button class="btn btn-sm" onclick="queueUI.controlSweep(${sweep.id}, 'pause')">Pause</button>` : ''}
                    ${sweep.status === 'paused' ? `<button class="btn btn-sm" onclick="queueUI.controlSweep(${sweep.id}, 'resume')">Resume</button>` : ''}
                    ${sweep.status !== 'completed' && sweep.status !== 'cancelled' ? `<button class="btn btn-sm btn-danger" onclick="queueUI.controlSweep(${sweep.id}, 'cancel')">Cancel</button>` : ''}
                    <button class="btn btn-sm" onclick="queueUI.showErrors(${sweep.id})" title="Show the failed runs for this sweep">Errors</button>
                    <button class="btn btn-sm btn-danger" onclick="queueUI.deleteSweep(${sweep.id})" title="Delete this sweep and its runs">Delete</button>
                </div>
            `;

            container.appendChild(card);
        });
    }

    updateStats() {
        const container = document.getElementById('queueStats');
        
        const stats = {
            total: this.sweeps.length,
            running: this.sweeps.filter(s => s.status === 'running').length,
            queued: this.sweeps.filter(s => s.status === 'queued').length,
            completed: this.sweeps.filter(s => s.status === 'completed').length,
            failed: this.sweeps.filter(s => s.status === 'failed').length,
        };

        container.innerHTML = `
            <div class="stat-card">
                <div class="stat-value">${stats.total}</div>
                <div class="stat-label">Total Sweeps</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">${stats.running}</div>
                <div class="stat-label">Running</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">${stats.queued}</div>
                <div class="stat-label">Queued</div>
            </div>
            <div class="stat-card">
                <div class="stat-value">${stats.completed}</div>
                <div class="stat-label">Completed</div>
            </div>
        `;

        // Update progress bar
        const totalCompleted = this.sweeps.reduce((sum, s) => sum + s.completed_count, 0);
        const totalCombinations = this.sweeps.reduce((sum, s) => sum + s.total_combinations, 0);
        
        if (totalCombinations > 0) {
            const progress = (totalCompleted / totalCombinations) * 100;
            document.getElementById('progressBar').style.width = `${progress}%`;
        }
    }

    async controlSweep(batchId, action) {
        try {
            await api.controlSweep(batchId, action);
            await this.loadSweeps();
        } catch (error) {
            alertModal.show(`${action} Sweep Failed`, error.message);
        }
    }

    async controlAllSweeps(action) {
        const runningSweeps = this.sweeps.filter(s =>
            s.status === 'running' || s.status === 'paused' || s.status === 'queued'
        );

        if (runningSweeps.length === 0) {
            alertModal.show('Queue', 'No active sweeps to control');
            return;
        }

        if (!(await alertModal.confirm(`Confirm ${action}`, `Are you sure you want to ${action} ${runningSweeps.length} sweep(s)?`))) {
            return;
        }

        try {
            await Promise.all(
                runningSweeps.map(sweep => api.controlSweep(sweep.id, action))
            );
            await this.loadSweeps();
        } catch (error) {
            alertModal.show('Control Sweeps Failed', error.message);
        }
    }

    async deleteSweep(batchId) {
        const sweep = this.sweeps.find(s => s.id === batchId);
        const label = sweep ? sweep.name : `sweep #${batchId}`;

        if (sweep && (sweep.status === 'running' || sweep.status === 'queued')) {
            alertModal.show('Delete Sweep', 'Cancel the sweep first, then delete it.');
            return;
        }

        if (!(await alertModal.confirm('Delete Sweep', `Delete ${label}? This also removes its backtest runs. This cannot be undone.`))) {
            return;
        }

        try {
            await api.deleteSweep(batchId);
            await this.loadSweeps();
            if (window.resultsUI && typeof resultsUI.loadRuns === 'function') {
                await resultsUI.loadRuns();
            }
        } catch (error) {
            alertModal.show('Delete Sweep Failed', error.message);
        }
    }

    async deleteAllCompleted() {
        const deletable = this.sweeps.filter(s => s.status !== 'running' && s.status !== 'queued');
        if (deletable.length === 0) {
            alertModal.show('Delete Sweeps', 'No deletable sweeps (none are finished or cancelled).');
            return;
        }
        if (!(await alertModal.confirm('Delete Sweeps', `Delete ${deletable.length} finished/cancelled sweep(s) and all their runs? This cannot be undone.`))) {
            return;
        }
        try {
            for (const sweep of deletable) {
                await api.deleteSweep(sweep.id);
            }
            await this.loadSweeps();
            if (window.resultsUI && typeof resultsUI.loadRuns === 'function') {
                await resultsUI.loadRuns();
            }
        } catch (error) {
            alertModal.show('Delete Sweeps Failed', error.message);
        }
    }

    destroy() {
        if (this.refreshInterval) {
            clearInterval(this.refreshInterval);
        }
    }
}

const queueUI = new QueueUI();