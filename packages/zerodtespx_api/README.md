# dtespx_client

Async Python client for the 0DTE SPX Trading Simulator API (`https://api.0dtespx.com`).

## Features

- **Async HTTP client** using `httpx` with connection pooling and concurrency control
- **Automatic authentication** with bare-token `Authorization` header (no `Bearer` prefix)
- **Credential storage** with Fernet encryption (0600 permissions)
- **Auto-relogin** on 401 responses
- **Retry logic** with exponential backoff and jitter for 429/5xx errors
- **Type-safe models** with Pydantic v2 and Decimal support for monetary values
- **Mock client** for testing without network access

## Installation

```bash
cd packages/zerodtespx_api
pip install -e .
```

## Usage

### Basic Authentication

```python
from dtespx_client import DteSpxClient

async with DteSpxClient() as client:
    await client.authenticate("user@example.com", "password")
    
    user = await client.get_user()
    print(f"Logged in as {user.email}, usage: {user.usage_percent}%")
```

### With Credential Persistence

```python
from dtespx_client import DteSpxClient, FernetCredentialStore

store = FernetCredentialStore(key_file="data/.secret.key")

async with DteSpxClient(credential_store=store) as client:
    # Login and store credentials for auto-relogin
    await client.login_and_store("user@example.com", "password", persist=True)
    
    # Later, restore session automatically
    await client.restore_session()
```

### Strategy Validation

```python
from dtespx_client import DteSpxClient

async with DteSpxClient(email="user@example.com", password="secret") as client:
    await client.authenticate("user@example.com", "secret")
    
    result = await client.validate_strategy("def main(ctx): pass")
    
    if result.valid:
        print("Strategy is valid")
    else:
        for error in result.errors:
            print(f"Error: {error}")
```

### Strategy Preview (Backtest)

```python
from dtespx_client import DteSpxClient

async with DteSpxClient(email="user@example.com", password="secret") as client:
    await client.authenticate("user@example.com", "secret")
    
    # Start preview
    response = await client.preview_strategy(
        source="def main(ctx): ...",
    )
    
    print(f"Source hash: {response.source_hash}")
    print(f"Status: {response.status}")
    
    # Poll for results
    results = await client.preview_results(response.source_hash)
    
    if results.status == "completed":
        print(f"Total P&L: ${results.metrics['total_pnl']}")
        print(f"Win rate: {results.metrics['win_rate']}")
```

### Configuration-Based Preview

```python
config = {
    "strategy_id": "orb_vix_pcs",
    "params": {
        "DAYS_OF_WEEK": ["Monday", "Tuesday"],
        "VIX_MIN": 15,
        "PROFIT_TARGET_PCT": 0.1,
    }
}

response = await client.preview_strategy(config=config)
```

### Mock Client for Testing

```python
from dtespx_client import MockDteSpxClient

async with MockDteSpxClient() as client:
    # No network calls, instant responses
    result = await client.validate_strategy("def main(ctx): pass")
    print(f"Valid: {result.valid}")
```

The mock's `validate_strategy` is an offline syntax check only: it parses the
source as standard Starlark with `starlark-pyo3` (`pip install -e .[mock]`)
and reports a syntax error with its line and column (`error="invalid_source"`,
`message`, `mock=True`). Without the parser it only rejects Python-only
statements (import, class, try/except). Platform rules (the `ctx` API, the
24 KB limit) are not simulated, and every preview result is synthetic.

## API Reference

### DteSpxClient

Main client class.

**Constructor:**
- `email`: Optional email for auto-login
- `password`: Optional password for auto-login
- `token`: Optional pre-existing token
- `base_url`: API base URL (default: `https://api.0dtespx.com`)
- `timeout`: Request timeout in seconds (default: 30.0)
- `max_retries`: Maximum retry attempts (default: 3)
- `concurrency`: Max concurrent requests (default: 8)
- `credential_store`: Optional `CredentialStore` instance for persistence

**Methods:**
- `async authenticate(email, password)`: Authenticate with credentials
- `async login_and_store(email, password, persist=True)`: Login and optionally persist
- `set_token(token)`: Set a pre-existing token
- `async logout()`: Logout and clear credentials
- `async restore_session()`: Restore session from stored credentials
- `async health()`: Check API health
- `async get_user()`: Get current user info
- `async validate_strategy(source)`: Validate Starlark source code
- `async preview_strategy(source=None, config=None)`: Start a preview backtest
- `async preview_results(source_hash)`: Get preview results
- `async abandon_preview(source_hash)`: Cancel a preview
- `async close()`: Close the HTTP client

### CredentialStore

Abstract base class for credential storage.

**Methods:**
- `save(email, password)`: Store credentials
- `load()`: Load credentials, returns `(email, password)` or `None`
- `clear()`: Remove stored credentials

### FernetCredentialStore

Concrete implementation using Fernet symmetric encryption.

**Constructor:**
- `key_file`: Path to key file (default: `data/.secret.key`)

### Exceptions

- `DteSpxError`: Base exception
- `AuthError`: Authentication failed
- `ValidationError`: Validation failed
- `RateLimitError`: HTTP 429 (rate limit)
- `ApiError`: Generic API error

## License

MIT