/**
 * Authentication UI management
 */

class AuthUI {
    constructor() {
        this.isLoggedIn = false;
        this.userEmail = null;
        // From /api/health: true / false, or null while unknown.
        this.apiReachable = null;
        this.mode = null;
    }

    /** Record the backend's health answer; the header dot combines it with login state. */
    setHealth(health) {
        if (health && typeof health === 'object') {
            this.apiReachable = typeof health.api_reachable === 'boolean' ? health.api_reachable : null;
            this.mode = health.mode || null;
        } else {
            this.apiReachable = false;
            this.mode = null;
        }
        this.updateUI();
    }

    async init() {
        // Check if already logged in
        try {
            const user = await api.getUser();
            this.isLoggedIn = true;
            this.userEmail = user.email;
            this.updateUI();
        } catch (error) {
            // 401 = logged out (expected); anything else is reported.
            if (error && error.status && error.status !== 401) {
                console.error('Session check failed:', error);
            }
            this.isLoggedIn = false;
            this.updateUI();
        }

        // Login form handler
        document.getElementById('loginForm').addEventListener('submit', (e) => {
            e.preventDefault();
            this.handleLogin();
        });

        // Login button
        document.getElementById('loginBtn').addEventListener('click', () => {
            this.showLoginPanel();
        });

        // Logout button
        document.getElementById('logoutBtn').addEventListener('click', () => {
            this.handleLogout();
        });
    }

    async handleLogin() {
        const email = document.getElementById('email').value;
        const password = document.getElementById('password').value;

        try {
            const result = await api.login(email, password);
            // The password must not linger in the (hidden) form.
            document.getElementById('password').value = '';
            this.isLoggedIn = true;
            this.userEmail = result.email;
            this.updateUI();
            this.hideLoginPanel();
            this.showMainApp();
        } catch (error) {
            alertModal.show('Login Failed', error.message);
        }
    }

    async handleLogout() {
        try {
            await api.logout();
            this.isLoggedIn = false;
            this.userEmail = null;
            this.updateUI();
            this.hideMainApp();
            this.showLoginPanel();
        } catch (error) {
            alertModal.show('Logout Failed', error.message);
        }
    }

    updateUI() {
        const statusIndicator = document.getElementById('statusIndicator');
        const authText = document.getElementById('authText');
        const loginBtn = document.getElementById('loginBtn');
        const logoutBtn = document.getElementById('logoutBtn');

        if (this.isLoggedIn) {
            // Logged in is not "connected" when the platform cannot be reached.
            const degraded = this.apiReachable === false && this.mode !== 'mock';
            statusIndicator.className = `status-indicator ${degraded ? 'status-degraded' : 'status-connected'}`;
            statusIndicator.title = degraded
                ? 'Logged in, but the 0dtespx API is not reachable'
                : 'Logged in';
            authText.textContent = this.userEmail;
            loginBtn.style.display = 'none';
            logoutBtn.style.display = 'inline-block';
        } else {
            statusIndicator.className = 'status-indicator status-disconnected';
            statusIndicator.title = 'Not logged in';
            authText.textContent = 'Not logged in';
            loginBtn.style.display = 'inline-block';
            logoutBtn.style.display = 'none';
        }
    }

    showLoginPanel() {
        this.hideMainApp();
        document.getElementById('loginPanel').style.display = 'block';
    }

    hideLoginPanel() {
        document.getElementById('loginPanel').style.display = 'none';
    }

    showMainApp() {
        this.hideLoginPanel();
        document.getElementById('strategyPanel').style.display = 'block';
        document.getElementById('sweepPanel').style.display = 'block';
        const skip = document.getElementById('skipToSweep');
        if (skip) skip.hidden = false;
        document.getElementById('queuePanel').style.display = 'block';
        document.getElementById('resultsPanel').style.display = 'block';
    }

    hideMainApp() {
        document.getElementById('strategyPanel').style.display = 'none';
        document.getElementById('sweepPanel').style.display = 'none';
        const skip = document.getElementById('skipToSweep');
        if (skip) skip.hidden = true;
        document.getElementById('queuePanel').style.display = 'none';
        document.getElementById('resultsPanel').style.display = 'none';
    }
}

const authUI = new AuthUI();