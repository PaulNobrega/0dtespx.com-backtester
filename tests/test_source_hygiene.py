"""Source files of the backend lane use one line-ending convention (OPT-23).

``backend/optimizers/manager.py`` was committed with ``\\r\\r\\r\\r\\n`` endings,
so tracebacks pointed at the wrong lines. Every line must end in exactly
``\\n`` or ``\\r\\n`` (no bare carriage returns) and a file must not mix them.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FILES = sorted(
    [*ROOT.glob("backend/optimizers/*.py"),
     *(ROOT / "backend" / name for name in ("main.py", "models.py", "database.py", "metrics.py", "config.py")),
     *ROOT.glob("packages/zerodtespx_api/dtespx_client/*.py")]
)


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_line_endings_are_consistent(path):
    data = path.read_bytes()
    crlf = data.count(b"\r\n")
    assert data.count(b"\r") == crlf, "bare carriage returns (\\r without \\n)"
    assert crlf in (0, data.count(b"\n")), "mixed LF and CRLF line endings"
