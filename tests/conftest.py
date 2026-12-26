import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from box import Box


@pytest.fixture
def box(tmp_path):
    made = Box(tmp_path)
    yield made
    made.close()
