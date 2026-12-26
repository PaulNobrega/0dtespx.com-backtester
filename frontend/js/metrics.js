/**
 * Metric catalog (GET /api/metrics) and null-safe value formatting.
 *
 * CONTRACT.md: `null` means unavailable and renders as an em dash; `0` is a
 * real value and renders as 0. Drawdowns arrive as magnitudes (>= 0) and are
 * shown with a minus sign.
 */

/** Used when the backend has no /api/metrics (older servers) - same shape. */
const FALLBACK_METRICS = [
    { key: 'total_pnl', label: 'Total P&L', unit: 'usd', direction: 'maximize', objective: true },
    { key: 'net_pnl', label: 'Net P&L', unit: 'usd', direction: 'maximize', objective: true },
    { key: 'gross_pnl', label: 'Gross P&L', unit: 'usd', direction: 'maximize', objective: false },
    { key: 'total_commissions', label: 'Fees & commissions', unit: 'usd', direction: 'minimize', objective: false },
    { key: 'cagr_pct', label: 'CAGR', unit: 'percent', direction: 'maximize', objective: true },
    { key: 'total_return_pct', label: 'Total return', unit: 'percent', direction: 'maximize', objective: true },
    { key: 'win_rate', label: 'Win rate', unit: 'percent', direction: 'maximize', objective: true },
    { key: 'sharpe_ratio', label: 'Sharpe ratio', unit: 'ratio', direction: 'maximize', objective: true },
    { key: 'sortino_ratio', label: 'Sortino ratio', unit: 'ratio', direction: 'maximize', objective: true },
    { key: 'calmar_ratio', label: 'Calmar ratio', unit: 'ratio', direction: 'maximize', objective: true },
    {
        key: 'mar_ratio', label: 'MAR ratio', unit: 'ratio', direction: 'maximize', objective: true,
        description: 'MAR ratio = CAGR % / max drawdown %, both over the whole backtest period. Unavailable when '
            + 'either value is unknown or the run has no drawdown; negative when CAGR is negative.',
    },
    { key: 'recovery_factor', label: 'Recovery factor', unit: 'ratio', direction: 'maximize', objective: true },
    { key: 'profit_factor', label: 'Profit factor', unit: 'ratio', direction: 'maximize', objective: true },
    { key: 'max_drawdown', label: 'Max drawdown ($)', unit: 'usd', direction: 'minimize', objective: true },
    { key: 'max_drawdown_pct', label: 'Max drawdown (%)', unit: 'percent', direction: 'minimize', objective: true },
    { key: 'volatility', label: 'Volatility (annualised)', unit: 'percent', direction: 'minimize', objective: true },
    { key: 'avg_trade_pnl', label: 'Average P&L per trade', unit: 'usd', direction: 'maximize', objective: true },
    { key: 'expectancy', label: 'Expectancy', unit: 'usd', direction: 'maximize', objective: true },
    { key: 'largest_win', label: 'Largest win', unit: 'usd', direction: 'maximize', objective: false },
    { key: 'largest_loss', label: 'Largest loss', unit: 'usd', direction: 'maximize', objective: false },
    { key: 'avg_winning_trade', label: 'Average win', unit: 'usd', direction: 'maximize', objective: false },
    { key: 'avg_losing_trade', label: 'Average loss', unit: 'usd', direction: 'maximize', objective: false },
    { key: 'trade_count', label: 'Trades', unit: 'count', direction: 'maximize', objective: false },
    { key: 'winning_trades', label: 'Winning trades', unit: 'count', direction: 'maximize', objective: false },
    { key: 'losing_trades', label: 'Losing trades', unit: 'count', direction: 'minimize', objective: false },
    { key: 'consecutive_wins', label: 'Longest win streak', unit: 'count', direction: 'maximize', objective: false },
    { key: 'consecutive_losses', label: 'Longest loss streak', unit: 'count', direction: 'minimize', objective: false },
    { key: 'avg_holding_time_minutes', label: 'Average holding time', unit: 'minutes', direction: 'minimize', objective: false },
];

const UNITS = ['usd', 'percent', 'ratio', 'count', 'minutes'];

/** Null-safe formatting. Every function returns the em dash for "unavailable". */
const fmt = {
    DASH: '\u2014',

    /** A finite number, or null for null / undefined / '' / NaN / non-numeric text. */
    num(value) {
        if (value === null || value === undefined || typeof value === 'boolean') return null;
        if (typeof value === 'string' && value.trim() === '') return null;
        const n = typeof value === 'number' ? value : Number(value);
        return Number.isFinite(n) ? n : null;
    },

    fixed(value, digits = 2) {
        const n = fmt.num(value);
        if (n === null) return fmt.DASH;
        return n.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
    },

    usd(value, digits = 2) {
        const n = fmt.num(value);
        if (n === null) return fmt.DASH;
        return new Intl.NumberFormat('en-US', {
            style: 'currency', currency: 'USD',
            minimumFractionDigits: digits, maximumFractionDigits: digits,
        }).format(n);
    },

    pct(value, digits = 2) {
        const n = fmt.num(value);
        return n === null ? fmt.DASH : `${fmt.fixed(n, digits)}%`;
    },

    count(value) {
        const n = fmt.num(value);
        return n === null ? fmt.DASH : Math.round(n).toLocaleString('en-US');
    },

    /** A byte size in words: "812 bytes", "48.2 KB", "2.9 MB" (1 KB = 1,024 bytes). */
    bytes(value) {
        const n = fmt.num(value);
        if (n === null || n < 0) return fmt.DASH;
        if (n < 1024) return `${Math.round(n).toLocaleString('en-US')} byte${Math.round(n) === 1 ? '' : 's'}`;
        const units = ['KB', 'MB', 'GB', 'TB'];
        let size = n / 1024;
        let i = 0;
        while (size >= 1024 && i < units.length - 1) {
            size /= 1024;
            i += 1;
        }
        return `${size.toLocaleString('en-US', { maximumFractionDigits: size >= 100 ? 0 : 1 })} ${units[i]}`;
    },

    /** "1 run" / "3 runs" (thousands separated); ``many`` defaults to ``one`` + "s". */
    plural(value, one, many = `${one}s`) {
        const n = fmt.num(value);
        if (n === null) return `${fmt.DASH} ${many}`;
        return `${fmt.count(n)} ${Math.abs(n) === 1 ? one : many}`;
    },

    /** "1 run" / "3 runs". */
    runs(value) {
        return fmt.plural(value, 'run');
    },

    minutes(value) {
        const n = fmt.num(value);
        return n === null ? fmt.DASH : `${fmt.fixed(n, 1)} min`;
    },

    /** Format by catalog unit. */
    byUnit(unit, value) {
        switch (unit) {
            case 'usd': return fmt.usd(value);
            case 'percent': return fmt.pct(value);
            case 'count': return fmt.count(value);
            case 'minutes': return fmt.minutes(value);
            case 'ratio':
            default: return fmt.fixed(value, unit === 'ratio' ? 3 : 2);
        }
    },

    /**
     * A drawdown magnitude shown as a loss: "-$12,774.00". 0 shows as "$0.00".
     * Legacy rows that stored a signed (negative) drawdown are shown the same way.
     */
    drawdownUsd(value) {
        const n = fmt.num(value);
        if (n === null) return fmt.DASH;
        const mag = Math.abs(n);
        return mag === 0 ? fmt.usd(0) : `-${fmt.usd(mag)}`;
    },

    drawdownPct(value, digits = 2) {
        const n = fmt.num(value);
        if (n === null) return fmt.DASH;
        const mag = Math.abs(n);
        return mag === 0 ? fmt.pct(0, digits) : `-${fmt.pct(mag, digits)}`;
    },

    /** "-$12,774.00 (-12.76%)" per CONTRACT.md. */
    drawdown(usdValue, pctValue) {
        return `${fmt.drawdownUsd(usdValue)} (${fmt.drawdownPct(pctValue)})`;
    },

    /** Escape text for HTML (attribute or element content). */
    escape(value) {
        return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (c) => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    },

    /** ISO timestamp -> Date. Strings without a zone are the backend's UTC. */
    parseTime(value) {
        if (!value) return null;
        let text = String(value).trim();
        if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(text) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(text)) {
            text = `${text.replace(' ', 'T')}Z`;
        }
        const d = new Date(text);
        return Number.isNaN(d.getTime()) ? null : d;
    },

    /** Local wall-clock time; the date is added when it is not today. */
    time(value) {
        const d = value instanceof Date ? value : fmt.parseTime(value);
        if (!d) return fmt.DASH;
        const now = new Date();
        const sameDay = d.toDateString() === now.toDateString();
        const t = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        return sameDay ? t : `${d.toLocaleDateString('en-CA')} ${t}`;
    },

    /** Seconds -> "1h 02m", "3m 05s", "42s". */
    duration(seconds) {
        const s = fmt.num(seconds);
        if (s === null || s < 0) return fmt.DASH;
        const total = Math.round(s);
        const h = Math.floor(total / 3600);
        const m = Math.floor((total % 3600) / 60);
        const sec = total % 60;
        if (h) return `${h}h ${String(m).padStart(2, '0')}m`;
        if (m) return `${m}m ${String(sec).padStart(2, '0')}s`;
        return `${sec}s`;
    },
};

/** The backend's metric catalog, loaded once; falls back to FALLBACK_METRICS. */
class MetricCatalog {
    constructor() {
        this.metrics = FALLBACK_METRICS.map(m => Object.assign({}, m));
        this.source = 'fallback';
        this._loading = null;
    }

    load() {
        if (this._loading) return this._loading;
        this._loading = api.getMetrics()
            .then((res) => {
                const list = res && Array.isArray(res.metrics) ? res.metrics : null;
                const valid = (list || []).filter(m => m && typeof m.key === 'string' && m.key);
                if (valid.length) {
                    this.metrics = valid.map(m => ({
                        key: m.key,
                        label: m.label || m.key,
                        unit: UNITS.includes(m.unit) ? m.unit : 'ratio',
                        direction: m.direction === 'minimize' ? 'minimize' : 'maximize',
                        objective: m.objective !== false,
                        description: typeof m.description === 'string' ? m.description : '',
                    }));
                    this.source = 'api';
                }
                return this.metrics;
            })
            .catch(() => this.metrics);
        return this._loading;
    }

    get(key) {
        return this.metrics.find(m => m.key === key) || null;
    }

    has(key) {
        return !!this.get(key);
    }

    label(key) {
        const m = this.get(key);
        return m ? m.label : String(key);
    }

    /** Label with its unit, for axis titles: "Total P&L ($)", "Win rate (%)". */
    axisLabel(key) {
        const m = this.get(key);
        if (!m) return String(key);
        if (/\((\$|%)\)\s*$/.test(m.label)) return m.label;
        const suffix = { usd: ' ($)', percent: ' (%)', minutes: ' (min)' }[m.unit] || '';
        return m.label + suffix;
    }

    unit(key) {
        const m = this.get(key);
        return m ? m.unit : null;
    }

    /** The backend's description of a metric ('' when it has none). */
    description(key) {
        const m = this.get(key);
        return m && m.description ? m.description : '';
    }

    direction(key) {
        const m = this.get(key);
        return m ? m.direction : 'maximize';
    }

    objectives() {
        return this.metrics.filter(m => m.objective);
    }

    format(key, value) {
        if (key === 'max_drawdown') return fmt.drawdownUsd(value);
        if (key === 'max_drawdown_pct') return fmt.drawdownPct(value);
        return fmt.byUnit(this.unit(key), value);
    }
}

const metricCatalog = new MetricCatalog();
