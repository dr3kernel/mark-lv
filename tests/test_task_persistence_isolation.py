"""
tests/test_task_persistence_isolation.py — Guarantees that tests never touch the real
data/active_task.json (or its .bak) through the default task persistence path.
"""

from pathlib import Path

from core import task_manager, task_persistence
from core.task_manager import TaskManager
from core.task_persistence import (
    clear_persisted_task,
    load_persisted_task,
    save_persisted_task,
)

REAL_TASK_FILE = Path(__file__).resolve().parent.parent / "data" / "active_task.json"
REAL_BACKUP_FILE = REAL_TASK_FILE.with_suffix(REAL_TASK_FILE.suffix + ".bak")


def _real_state():
    """Read-only snapshot of the real persistence files (existence + content)."""
    return tuple(
        (p.exists(), p.read_bytes() if p.exists() else None)
        for p in (REAL_TASK_FILE, REAL_BACKUP_FILE)
    )


def test_default_task_file_redirected_to_tmp_path(tmp_path, isolate_task_persistence):
    """The default persistence path must live inside tmp_path, never in the real data/."""
    default = Path(task_persistence.DEFAULT_TASK_FILE).resolve()
    assert default == isolate_task_persistence.resolve()
    assert tmp_path.resolve() in default.parents
    assert default != REAL_TASK_FILE.resolve()

    # Functions imported by name consult the module-level constant at call time.
    save_persisted_task({"task_id": "task_iso", "status": "RUNNING"})
    assert default.exists()
    assert load_persisted_task()["task_id"] == "task_iso"
    clear_persisted_task()
    assert not default.exists()


def test_create_and_complete_task_uses_only_temporary_persistence(isolate_task_persistence):
    """create_task/complete must persist and clear only the temporary file."""
    before = _real_state()

    tm = TaskManager()
    task = tm.create_task("isolation_check", steps=["step1"])
    assert isolate_task_persistence.exists()
    assert load_persisted_task()["task_id"] == task.id
    assert _real_state() == before

    task.complete("ok")
    assert not isolate_task_persistence.exists()
    assert _real_state() == before
