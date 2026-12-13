"""The virtual-printer process ingests prints through ``library.store_imported_file_sync`` and
enters the task modules cold; that must not trip the celery_app <-> pipeline import cycle."""

import subprocess
import sys
from pathlib import Path

CODE = """
from types import SimpleNamespace
from app.services import library
try:
    library.store_imported_file_sync(None, model=SimpleNamespace(id=1), revision=None, staged=None)
except Exception as e:  # the imports ran; the fake arguments fail afterwards
    assert "circular" not in str(e) and not isinstance(e, ImportError), repr(e)
"""


def test_store_imported_file_sync_imports_cold() -> None:
    r = subprocess.run(
        [sys.executable, "-c", CODE],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr[-600:]
