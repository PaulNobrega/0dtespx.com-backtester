/**
 * Authentication UI management
 */

class AuthUI {
    constructor() {
        this.isLoggedIn = false;
        this.userEmail = null;
    }

    async init() {
        // Check if already logged in
        try {
            const user = await api.getUser();
            this.isLoggedIn = true;
            this.userEmail = user.email;
            this.updateUI();
        } catch (error) {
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
            statusIndicator.className = 'status-indicator status-connected';
            authText.textContent = this.userEmail;
            loginBtn.style.display = 'none';
            logoutBtn.style.display = 'inline-block';
        } else {
            statusIndicator.className = 'status-indicator status-disconnected';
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
        document.getElementById('queuePanel').style.display = 'block';
        document.getElementById('resultsPanel').style.display = 'block';
    }

    hideMainApp() {
        document.getElementById('strategyPanel').style.display = 'none';
        document.getElementById('sweepPanel').style.display = 'none';
        document.getElementById('queuePanel').style.display = 'none';
        document.getElementById('resultsPanel').style.display = 'none';
    }
}

const authUI = new AuthUI();