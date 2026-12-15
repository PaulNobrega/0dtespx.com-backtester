/**
 * API client for backend communication
 */

const API_BASE = '';

class ApiClient {
    async request(endpoint, options = {}, { raw = false } = {}) {
        const url = `${API_BASE}${endpoint}`;
        let body = options.body;
        // A plain object body is serialized here so callers can pass structured
        // payloads; strings are assumed to already be JSON.
        if (body && typeof body !== 'string') {
            try {
                body = JSON.stringify(body);
            } catch (error) {
                throw new Error(`Cannot serialize request body: ${error.message}`);
            }
        }
        const config = {
            headers: {
                'Content-Type': 'application/json',
                ...options.headers,
            },
            method: options.method || 'GET',
            ...(body !== undefined ? { body } : {}),
        };

        try {
            const response = await fetch(url, config);

            if (!response.ok) {
                const error = await response.json().catch(() => ({ detail: response.statusText }));
                throw new Error(error.detail || `HTTP ${response.status}`);
            }

            return raw ? response : await response.json();
        } catch (error) {
            console.error('API request failed:', error);
            throw error;
        }
    }

    // Health
    async health() {
        return this.request('/api/health');
    }

    async systemStatus() {
        return this.request('/api/system/status');
    }

    // Authentication
    async login(email, password) {
        return this.request('/api/auth/login', {
            method: 'POST',
            body: { email, password },
        });
    }

    async logout() {
        return this.request('/api/auth/logout', { method: 'POST' });
    }

    async getUser() {
        return this.request('/api/auth/user');
    }

    // Strategies
    /** Validate a strategy *definition* by generating and checking its Starlark. */
    async validateDefinition(payload) {
        return this.request('/api/strategies/validate-definition', {
            method: 'POST',
            body: payload,
        });
    }

    async validateStrategy(source) {
        return this.request('/api/strategies/validate', {
            method: 'POST',
            body: { source },
        });
    }

    async importStrategies(strategies) {
        return this.request('/api/strategies/import', {
            method: 'POST',
            body: { strategies },
        });
    }

    async listStrategies() {
        return this.request('/api/strategies');
    }

    async getStrategy(strategyUuid) {
        return this.request(`/api/strategies/${strategyUuid}`);
    }

    async updateStrategy(strategyUuid, config) {
        return this.request(`/api/strategies/${strategyUuid}`, {
            method: 'PUT',
            body: config,
        });
    }

    async deleteStrategy(strategyUuid) {
        return this.request(`/api/strategies/${strategyUuid}`, { method: 'DELETE' });
    }

    async deleteAllStrategies() {
        return this.request('/api/strategies/all', { method: 'DELETE' });
    }

    async getSignals() {
        return this.request('/api/signals');
    }

    // Parameters
    async getParamCatalog() {
        return this.request('/api/params/catalog');
    }

    // Sweeps
    async createSweep(sweepConfig) {
        return this.request('/api/sweeps', {
            method: 'POST',
            body: sweepConfig,
        });
    }

    async listSweeps(limit = 50) {
        return this.request(`/api/sweeps?limit=${limit}`);
    }

    async getSweep(batchId) {
        return this.request(`/api/sweeps/${batchId}`);
    }

    async controlSweep(batchId, action) {
        return this.request(`/api/sweeps/${batchId}/control`, {
            method: 'POST',
            body: { action },
        });
    }

    async deleteSweep(batchId) {
        return this.request(`/api/sweeps/${batchId}`, { method: 'DELETE' });
    }

    async getSweepProgress(batchId) {
        return this.request(`/api/sweeps/${batchId}/progress`);
    }

    // Runs
    async listRuns(params = {}) {
        const query = new URLSearchParams(params).toString();
        return this.request(`/api/runs?${query}`);
    }

    async getRun(runId) {
        return this.request(`/api/runs/${runId}`);
    }

    async deleteRun(runId) {
        return this.request(`/api/runs/${runId}`, { method: 'DELETE' });
    }

    async deleteRuns(batchId = null) {
        const query = batchId != null ? `?batch_id=${batchId}` : '';
        return this.request(`/api/runs${query}`, { method: 'DELETE' });
    }

    // Backtest data import / export (real backend round trip)
    async exportRuns({ format = 'json', runIds = null, batchId = null } = {}) {
        const response = await this.request('/api/runs/export', {
            method: 'POST',
            body: { format, run_ids: runIds, batch_id: batchId },
        }, { raw: true });
        const disposition = response.headers.get('content-disposition') || '';
        const match = /filename="([^"]+)"/.exec(disposition);
        const filename = match ? match[1] : `runs_export_${Date.now()}.${format}`;
        return { blob: await response.blob(), filename };
    }

    async importRuns(runs) {
        return this.request('/api/runs/import', {
            method: 'POST',
            body: { runs },
        });
    }
}

const api = new ApiClient();