"""The slicer sidecar and the api ship as separate packages, so the embedded-settings
sanitizer exists twice. The copies (and so their key lists) must not drift apart."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_sanitizer_copies_are_identical() -> None:
    ours = REPO / "backend/app/pipeline/sanitize3mf.py"
    theirs = REPO / "slicer/app/sanitize.py"
    assert ours.read_bytes() == theirs.read_bytes(), "copy one over the other"
