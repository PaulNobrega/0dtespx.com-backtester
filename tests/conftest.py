"""Shared pytest setup.

* Puts the project root on sys.path so ``backend`` and ``packages`` import.
* Isolates the suite from real data. Before any backend module is imported,
  ``DATABASE_PATH`` and ``SECRET_KEY_FILE`` point into a throw-away directory,
  ``USE_MOCK`` is on and ``MARKET_DATA_AUTO_REFRESH`` is off, so no test can open
  ``data/backtester.db``, read stored credentials, reach api.0dtespx.com or
  start a market data refresh at startup.
* ``_isolated_storage`` (autouse): every test gets its own database file, its own
  market data runtime directory (``MARKET_DATA_DIR``, next to the database by
  default) and a fresh settings/database singleton; the market data loader is
  reset to the shipped data afterwards.
* ``api`` fixture: a FastAPI TestClient whose ``backend.main`` globals use that
  test's database.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SESSION_DIR = Path(tempfile.mkdtemp(prefix="backtester-tests-"))
os.environ["DATABASE_PATH"] = str(_SESSION_DIR / "session.db")
os.environ["SECRET_KEY_FILE"] = str(_SESSION_DIR / "secret.key")
os.environ["USE_MOCK"] = "true"
os.environ["MARKET_DATA_AUTO_REFRESH"] = "false"
os.environ.pop("MARKET_DATA_DIR", None)
os.environ.pop("MARKET_DATA_SOURCE_DIR", None)


def pytest_sessionfinish(session, exitstatus):
    try:
        from backend import database

        if database._db is not None:
            database._db.close()
    except Exception:
        pass
    shutil.rmtree(_SESSION_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolated_storage(tmp_path, monkeypatch):
    """Point settings and the global Database singleton at a per-test file."""
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY_FILE", str(tmp_path / "secret.key"))
    from backend import config, database
    from backend.signals import market_data

    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.setattr(database, "_db", None)
    runtime = market_data.runtime_dir()
    yield
    if database._db is not None:
        database._db.close()
    if market_data.runtime_dir() != runtime:  # an app started in this test pointed it at its tmp dir
        market_data.set_runtime_dir(runtime)


@pytest.fixture
def api(tmp_path, monkeypatch):
    """TestClient over backend.main with an isolated, initialised database."""
    from fastapi.testclient import TestClient

    from backend import database, main

    db = database.Database(tmp_path / "api.db")
    db.initialize()
    monkeypatch.setattr(database, "_db", db)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main.optimizer_manager, "db", db)
    with TestClient(main.app) as client:
        client.db = db
        yield client
    db.close()
