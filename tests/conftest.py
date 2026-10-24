import os
import sys
import tempfile
import pytest
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Ensure python bytecode is suppressed
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["PYTHONPYCACHEPREFIX"] = os.path.join(tempfile.gettempdir(), "mark-lv-etapa0", "pycache")


@pytest.fixture(autouse=True)
def isolate_config(monkeypatch, tmp_path):
    """Ensure tests never read or write to real config/api_keys.json or memory/."""
    fake_config_file = tmp_path / "api_keys.json"
    fake_config_file.write_text("{}", encoding="utf-8")

    from memory import config_manager
    monkeypatch.setattr(config_manager, "CONFIG_FILE", fake_config_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    yield fake_config_file



@pytest.fixture(autouse=True)
def isolate_task_persistence(monkeypatch, tmp_path):
    """Ensure tests never read, write or delete the real data/active_task.json (or its .bak)."""
    from core import task_persistence
    fake_task_file = tmp_path / "data" / "active_task.json"
    monkeypatch.setattr(task_persistence, "DEFAULT_TASK_FILE", fake_task_file)
    yield fake_task_file
