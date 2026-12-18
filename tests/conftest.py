import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "src" / "redaction_gateway" / "fixtures"


@pytest.fixture(scope="session")
def manifest() -> list[dict]:
    return json.loads((FIXTURES / "manifest.json").read_text())


@pytest.fixture(scope="session")
def clip(manifest) -> dict:
    return next(c for c in manifest if c["script_id"] == "PLN-01")


def clip_path(c: dict) -> Path:
    return FIXTURES / c["file"]
