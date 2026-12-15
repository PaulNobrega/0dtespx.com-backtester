/**
 * Results display and correlation UI
 */

class ResultsUI {
    constructor() {
        this.runs = [];
    }

    async init() {
        // Load runs
        await this.loadRuns();

        // Button handlers
        document.getElementById('exportRunsBtn').addEventListener('click', () => {
            this.exportRuns();
        });

        document.getElementById('importRunsBtn').addEventListener('click', () => {
            this.importRuns();
        });

        const deleteAllBtn = document.getElementById('deleteAllRunsBtn');
        if (deleteAllBtn) {
            deleteAllBtn.addEventListener('click', () => this.deleteAllRuns());
        }

        // Correlator controls
        document.getElementById('xParam').addEventListener('change', () => this.updateCorrelator());
        document.getElementById('yParam').addEventListener('change', () => this.updateCorrelator());
        document.getElementById('colorMetric').addEventListener('change', () => this.updateCorrelator());
    }

    async loadRuns() {
        try {
            const response = await api.listRuns({ limit: 100 });
            this.runs = response.runs;
            this.renderRuns();
            this.populateCorrelatorParams();
            // Draw immediately so the CAGR-vs-Win-Rate view is present without
            // the user having to touch the axis dropdowns.
            this.updateCorrelator();
        } catch (error) {
            console.error('Failed to load runs:', error);
        }
    }

    escape(value) {
        const str = String(value == null ? '' : value);
        return str.replace(/[&<>"']/g, (c) => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    }

    /** Pop the failure reason for a single run. */
    showError(runId) {
        const run = (this.runs || []).find(r => r.id === runId);
        if (!run) {
            api.getRun(runId).then(r => alertModal.show('Run #' + runId, r.error_message || 'No error recorded.'));
            return;
        }
        alertModal.show('Run #' + runId + ' failed', run.error_message || 'No error recorded.');
    }

    renderRuns() {
        const tbody = document.getElementById('runsTableBody');
        tbody.innerHTML = '';

        this.runs.forEach(run => {
            const row = document.createElement('tr');
            
            const statusClass = `status-${run.status}`;
            
            const failed = run.status === 'failed' || (run.error_message && run.error_message !== 'None');
            row.innerHTML = `
                <td>${run.id}</td>
                <td>${this.escape(run.strategy_id)}</td>
                <td><span class="status-badge ${statusClass}">${this.escape(run.status)}</span></td>
                <td>${failed
                    ? `<span class="run-error" title="${this.escape(run.error_message)}">error</span>`
                    : this.formatCurrency(run.total_pnl)}</td>
                <td>${run.win_rate != null ? Number(run.win_rate).toFixed(1) + '%' : 'N/A'}</td>
                <td>${run.sharpe_ratio ? Number(run.sharpe_ratio).toFixed(2) : 'N/A'}</td>
                <td>
                    <button class="btn btn-sm" onclick="resultsUI.viewRun(${run.id})">View</button>
                    ${failed ? `<button class="btn btn-sm" onclick="resultsUI.showError(${run.id})">Why?</button>` : ''}
                    <button class="btn btn-sm btn-danger" onclick="resultsUI.deleteRun(${run.id})">Delete</button>
                </td>
            `;
            
            tbody.appendChild(row);
        });
    }

    async deleteRun(runId) {
        if (!(await alertModal.confirm('Delete Run', `Delete run #${runId}? This cannot be undone.`))) {
            return;
        }
        try {
            await api.deleteRun(runId);
            await this.loadRuns();
        } catch (error) {
            alertModal.show('Delete Run Failed', error.message);
        }
    }

    async deleteAllRuns() {
        if (this.runs.length === 0) {
            alertModal.show('Results', 'No runs to delete');
            return;
        }
        if (!(await alertModal.confirm('Delete Runs', `Delete all ${this.runs.length} runs? This cannot be undone.`))) {
            return;
        }
        try {
            await api.deleteRuns();
            await this.loadRuns();
        } catch (error) {
            alertModal.show('Delete Runs Failed', error.message);
        }
    }

    formatCurrency(value) {
        if (value === null || value === undefined) return 'N/A';
        return new Intl.NumberFormat('en-US', {
            style: 'currency',
            currency: 'USD',
        }).format(value);
    }

    populateCorrelatorParams() {
        // Extract unique parameter names from runs
        const paramNames = new Set();

        this.runs.forEach(run => {
            if (run.params && typeof run.params === 'object') {
                Object.keys(run.params).forEach(key => paramNames.add(key));
            }
        });

        const xSelect = document.getElementById('xParam');
        const ySelect = document.getElementById('yParam');

        xSelect.innerHTML = '';
        ySelect.innerHTML = '';

        const addOpt = (select, value, label) => {
            const option = document.createElement('option');
            option.value = value;
            option.textContent = label || value;
            select.appendChild(option);
        };

        Array.from(paramNames).sort().forEach(param => {
            addOpt(xSelect, param);
            addOpt(ySelect, param);
        });

        const METRICS = [
            ['cagr_pct', 'CAGR (%)'],
            ['total_pnl', 'Total P&L ($)'],
            ['win_rate', 'Win Rate (%)'],
            ['sharpe_ratio', 'Sharpe Ratio'],
            ['sortino_ratio', 'Sortino Ratio'],
            ['profit_factor', 'Profit Factor'],
            ['max_drawdown_pct', 'Max Drawdown (%)'],
        ];
        METRICS.forEach(([value, label]) => {
            addOpt(xSelect, value, label);
            addOpt(ySelect, value, label);
        });

        // Default view: CAGR vs Win Rate, the two headline sweep metrics.
        const pick = (select, value) => {
            for (let i = 0; i < select.options.length; i++) {
                if (select.options[i].value === value) { select.selectedIndex = i; return; }
            }
        };
        pick(xSelect, 'cagr_pct');
        pick(ySelect, 'win_rate');
        const colorSelect = document.getElementById('colorMetric');
        if (colorSelect) pick(colorSelect, 'total_pnl');
    }

    updateCorrelator() {
        const xParam = document.getElementById('xParam').value;
        const yParam = document.getElementById('yParam').value;
        const colorMetric = document.getElementById('colorMetric').value;

        if (!xParam || !yParam) return;

        // Prepare data for Plotly scatter plot
        const xValues = [];
        const yValues = [];
        const colors = [];
        const texts = [];
        const runIds = [];

        this.runs.forEach(run => {
            if (!run) return;
            // Pull the two series from run.params when they are parameters,
            // otherwise from the run's own metric fields.
            const pick = (key) =>
                (run.params && run.params[key] !== undefined && run.params[key] !== null)
                    ? Number(run.params[key])
                    : Number(run[key]);

            const xv = pick(xParam);
            const yv = pick(yParam);
            if (!Number.isFinite(xv) || !Number.isFinite(yv)) return;

            xValues.push(xv);
            yValues.push(yv);
            runIds.push(run.id);

            const metricValue = run[colorMetric];
            colors.push(metricValue != null ? metricValue : 0);
            texts.push(
                `Run #${run.id}<br>${xParam}: ${xv}<br>${yParam}: ${yv}` +
                `<br>${colorMetric}: ${metricValue == null ? 'N/A' : metricValue}`
            );
        });

        const data = [{
            x: xValues,
            y: yValues,
            mode: 'markers',
            marker: {
                color: colors,
                size: 8,
                colorscale: 'Viridis',
                showscale: true,
                colorbar: {
                    title: colorMetric
                }
            },
            text: texts,
            hovertemplate: '%{text}<extra></extra>'
        }];
        this._scatterRunIds = runIds;

        const layout = {
            title: `${xParam} vs ${yParam}`,
            xaxis: { title: xParam },
            yaxis: { title: yParam },
            height: 500,
            margin: { l: 60, r: 60, t: 60, b: 60 }
        };

        Plotly.newPlot('correlatorPlot', data, layout, { responsive: true });

        // Click-to-inspect: resolve the clicked point back to its run id.
        const plotEl = document.getElementById('correlatorPlot');
        plotEl.removeAllListeners && plotEl.removeAllListeners('plotly_click');
        plotEl.on('plotly_click', (ev) => {
            const pt = ev.points && ev.points[0];
            if (!pt) return;
            const idx = pt.pointNumber != null ? pt.pointNumber : pt.pointIndex;
            const runId = this._scatterRunIds && this._scatterRunIds[idx];
            if (runId != null) {
                this.viewRun(runId);
            } else {
                // Fall back to matching the coordinates against loaded runs.
                const match = this.runs.find(
                    r => r.params
                        && Number(r.params[xParam]) === Number(xValues[idx])
                        && Number(r.params[yParam]) === Number(yValues[idx])
                );
                if (match) this.viewRun(match.id);
            }
        });
    }

    async viewRun(runId) {
        try {
            const run = await api.getRun(runId);
            
            const modal = document.getElementById('runDetailModal');
            const content = document.getElementById('runDetailContent');
            
            content.innerHTML = `
                <h4>Run #${run.id}</h4>
                <p><strong>Strategy:</strong> ${this.escape(run.strategy_id)}</p>
                <p><strong>Status:</strong> ${this.escape(run.status)}</p>
                ${run.error_message && run.error_message !== 'None'
                    ? `<p class="run-error-detail"><strong>Error:</strong> ${this.escape(run.error_message)}</p>`
                    : ''}

                <h5>Parameters</h5>
                <pre>${JSON.stringify(run.params, null, 2)}</pre>

                <h5>Metrics</h5>
                <table class="runs-table">
                    <tr><td>Total P&L</td><td>${this.formatCurrency(run.total_pnl)}</td></tr>
                    <tr><td>Net P&L</td><td>${this.formatCurrency(run.net_pnl)}</td></tr>
                    <tr><td>CAGR</td><td>${run.cagr_pct != null ? Number(run.cagr_pct).toFixed(2) + '%' : 'N/A'}</td></tr>
                    <tr><td>Win Rate</td><td>${run.win_rate ? run.win_rate.toFixed(2) + '%' : 'N/A'}</td></tr>
                    <tr><td>Sharpe Ratio</td><td>${run.sharpe_ratio != null ? run.sharpe_ratio.toFixed(3) : 'N/A'}</td></tr>
                    <tr><td>Sortino Ratio</td><td>${run.sortino_ratio != null ? run.sortino_ratio.toFixed(3) : 'N/A'}</td></tr>
                    <tr><td>Profit Factor</td><td>${run.profit_factor != null ? run.profit_factor.toFixed(3) : 'N/A'}</td></tr>
                    <tr><td>Max Drawdown</td><td>${this.formatCurrency(run.max_drawdown)} (${run.max_drawdown_pct != null ? run.max_drawdown_pct.toFixed(2) + '%' : 'N/A'})</td></tr>
                    <tr><td>Trade Count</td><td>${run.trade_count || 'N/A'}</td></tr>
                </table>

                <h5>P&L / Equity Curve</h5>
                <div id="runEquityPlot" style="height:320px;"></div>

                ${run.seasonality_hourly ? `
                    <h5>Seasonality (Hourly)</h5>
                    <div id="seasonalityPlot"></div>
                ` : ''}

                ${run.starlark_code ? `
                    <h5>Generated Starlark</h5>
                    <pre class="run-starlark">${this.escape(run.starlark_code)}</pre>
                ` : ''}
            `;

            modal.style.display = 'block';

            // Close handler
            document.getElementById('closeRunDetailModal').onclick = () => {
                modal.style.display = 'none';
            };

            this.drawRunEquityChart('runEquityPlot', run);

            // Draw seasonality chart if available
            if (run.seasonality_hourly) {
                this.drawSeasonalityChart('seasonalityPlot', run.seasonality_hourly);
            }
        } catch (error) {
            alertModal.show('Load Run Details Failed', error.message);
        }
    }

    drawRunEquityChart(containerId, run) {
        const container = document.getElementById(containerId);
        if (!container) return;
        const trades = Array.isArray(run.trades) ? run.trades : null;

        // Prefer per-trade equity when the backend stores it; fall back to a
        // cumulative curve built from the run's total P&L.
        let xVals = [];
        let yVals = [];
        if (trades && trades.length) {
            let cum = 0;
            trades.forEach((t, i) => {
                cum += Number(t.pnl || t.realized_pl || 0);
                xVals.push(t.exit_time || t.entry_time || `#${i + 1}`);
                yVals.push(cum);
            });
        } else {
                    // Real per-session data from the platform. Never synthesise a
                    // shape here: an invented curve reads as a fabricated result.
                    const curve = Array.isArray(run.equity_curve)
                        ? run.equity_curve
                        : (Array.isArray(run.daily_pnls) ? run.daily_pnls : []);

                                        // The platform reports a running equity level (`nlv`) per
                                        // day; per-trade rows report a `pnl` delta. Plot cumulative
                                        // P&L either way, relative to the first observation.
                                        if (curve.some((d) => d.nlv !== undefined)) {
                                            const first = Number(curve[0].nlv);
                                            curve.forEach((d, i) => {
                                                xVals.push(d.date || `#${i + 1}`);
                                                yVals.push(Number(d.nlv) - first);
                                            });
                                        } else {
                                            let cum = 0;
                                            curve.forEach((d, i) => {
                                                cum += Number(d.pnl ?? d.net_pnl ?? d.realized_pl ?? 0);
                                                xVals.push(d.date || `#${i + 1}`);
                                                yVals.push(cum);
                                            });
                                        }
        }

        if (!xVals.length) {
                    // Never fall back to an invented curve: show the absence instead.
                    container.innerHTML =
                        '<p class="plot-empty">No per-session equity data was stored for this run. ' +
                        'Older runs predate equity capture; re-run the sweep to record it.</p>';
                    return;
                }

                Plotly.newPlot(
            container,
            [{ x: xVals, y: yVals, mode: 'lines', name: `Run #${run.id}`, line: { color: '#e6a23c' } }],
            {
                margin: { l: 56, r: 18, t: 8, b: 32 },
                        xaxis: { title: 'Session', tickangle: -35 },
                yaxis: { title: 'Cumulative P&L ($)', zeroline: true },
                height: 300,
            },
            { responsive: true }
        );
    }

    drawSeasonalityChart(containerId, seasonalityData) {
        const hours = Object.keys(seasonalityData).sort();
        const values = hours.map(h => seasonalityData[h]);

        const data = [{
            x: hours,
            y: values,
            type: 'bar'
        }];

        const layout = {
            title: 'P&L by Hour',
            xaxis: { title: 'Hour' },
            yaxis: { title: 'P&L ($)' },
            height: 300
        };

        Plotly.newPlot(containerId, data, layout, { responsive: true });
    }

    exportRuns() {
        if (this.runs.length === 0) {
            alertModal.show('Results', 'No runs to export');
            return;
        }

        api.exportRuns({ format: 'json' })
            .then(({ blob, filename }) => {
                const url = URL.createObjectURL(blob);
                const link = document.createElement('a');
                link.href = url;
                link.download = filename;
                link.click();
                URL.revokeObjectURL(url);
            })
            .catch(error => alertModal.show('Export Runs Failed', error.message));
    }

    importRuns() {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = '.json';

        input.onchange = async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            try {
                const data = JSON.parse(await file.text());
                const runs = Array.isArray(data) ? data : (data.runs || []);
                const result = await api.importRuns(runs);

                const note = `Imported ${result.imported} runs, skipped ${result.skipped}.`;
                const errs = result.errors && result.errors.length
                    ? `\n${result.errors.slice(0, 3).join('\n')}`
                    : '';
                alertModal.show('Import Runs', note + errs);
                await this.loadRuns();
            } catch (error) {
                alertModal.show('Import Runs Failed', error.message);
            }
        };

        input.click();
    }
}

const resultsUI = new ResultsUI();