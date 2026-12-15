from __future__ import annotations

import os
from pathlib import Path


def default_data_dir() -> Path:
    root = os.getenv("LOCALAPPDATA")
    return (Path(root) if root else Path.home() / ".testpilot-ai") / "TestPilotAI"
