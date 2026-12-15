/**
 * Main application initialization
 */

document.addEventListener('DOMContentLoaded', async () => {
    console.log('0DTE SPX Backtester initializing...');

    // Initialize alert modal
    alertModal.init();

    // Initialize auth UI
    await authUI.init();

    // Show main app panels only when logged in; otherwise keep login prompt visible.
    if (authUI.isLoggedIn) {
        authUI.showMainApp();
    } else {
        authUI.showLoginPanel();
    }

    // Initialize UI components
    await strategyUI.init();
    await queueUI.init();
    await resultsUI.init();

    // Setup sweep form handler
    setupSweepForm();

    // Health check. Surface mock mode loudly: its metrics are synthetic,
    // so a bare reachable flag would let fake backtests read as real ones.
    try {
        const health = await api.health();
        console.log('API health:', health);
        const banner = document.getElementById('mockBanner');
        if (banner) banner.style.display = health && health.mode === 'mock' ? 'block' : 'none';
    } catch (error) {
        console.error('Health check failed:', error);
    }
});

/**
 * Setup sweep creation form
 */
function setupSweepForm() {
    const form = document.getElementById('sweepForm');

    form.addEventListener('submit', async (e) => {
        e.preventDefault();

        const formData = new FormData(form);

        const selected = strategyUI.getSelectedStrategies();
        if (selected.length === 0) {
            alertModal.show('Sweep Builder', 'Select at least one strategy in the Sweep Builder.');
            return;
        }

        const sweepConfig = {
            name: formData.get('sweepName'),
            strategy_ids: selected.map(s => s.id),
            sweep_mode: formData.get('sweepMode'),
            objective_metric: formData.get('objectiveMetric'),
            objective_direction: formData.get('objectiveDirection'),
            budget_pct: parseFloat(formData.get('budgetPct')),
            overwrite_existing: formData.get('overwriteExisting') === 'on',
            concurrency: parseInt(formData.get('concurrency')),
        };

        // All optimizer modes use the selected parameter ranges as their search
        // space; Optuna and Genetic additionally use evaluated scores to guide
        // subsequent trials.
        const ranges = strategyUI.getSweepRanges();
        if (Object.keys(ranges).length > 0) {
            sweepConfig.grid_params = ranges;
        }

        try {
            if (Object.keys(sweepConfig.grid_params || {}).length === 0) {
                alertModal.show(
                    'Sweep Builder',
                    'Enter at least one parameter range or a values list (for example Short Put Delta = 0.10, 0.16, 0.22, 0.28).'
                );
                return;
            }

            const result = await api.createSweep(sweepConfig);
            alertModal.show('Sweep Created', `Sweep created successfully! Batch ID: ${result.batch_id}`);

            // Refresh sweeps list
            await queueUI.loadSweeps();

            // Reset only the sweep name; the ranges stay so a follow-up sweep
            // does not have to be re-typed.
            const nameField = form.querySelector('#sweepName');
            if (nameField) nameField.value = '';
            strategyUI.updateTotalCombinations();
        } catch (error) {
            alertModal.show('Create Sweep Failed', error.message);
        }
    });

    // Update total combinations display when selection changes
    strategyUI.updateTotalCombinations();
}

// Export for global access
window.app = {
    authUI,
    strategyUI,
    queueUI,
    resultsUI,
    api,
};