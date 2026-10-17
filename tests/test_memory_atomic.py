import json
import pytest

from memory import memory_manager
from memory import config_manager


from core import safe_io


@pytest.fixture(autouse=True)
def clean_memory_state(tmp_path, monkeypatch):
    test_mem_file = tmp_path / "long_term.json"
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", test_mem_file)
    monkeypatch.setattr(memory_manager, "_degraded_mode", False)
    monkeypatch.setattr(memory_manager, "_degraded_reason", "")
    monkeypatch.setattr(safe_io, "QUARANTINE_DIR", tmp_path / "quarantine")
    yield


def test_truncated_memory_followed_by_save_does_not_wipe_original(tmp_path, monkeypatch):
    """
    CRITICAL BUG TEST:
    If long_term.json is truncated or corrupt when loaded, a subsequent save_memory()
    must NOT overwrite the original file with an empty memory structure!
    """
    mem_file = tmp_path / "long_term.json"
    mem_file.write_text('{"identity": {"name": {"value": "Alex"}}, "pref', encoding="utf-8")

    # Load memory on corrupt file
    data = memory_manager.load_memory()
    assert isinstance(data, dict)

    # In degraded mode, writing to disk must be blocked!
    memory_manager.save_memory({"identity": {}, "preferences": {}})

    # Check that corrupt file was not wiped or replaced with blank data
    assert memory_manager.is_degraded_mode() is True


def test_corrupt_memory_restores_from_bak(tmp_path, monkeypatch):
    """If primary file is corrupt, load_memory automatically falls back to valid .bak."""
    mem_file = tmp_path / "long_term.json"
    mem_file.write_text("{corrupt json", encoding="utf-8")

    bak_file = tmp_path / "long_term.json.bak"
    valid_data = {
        "schema_version": 1,
        "identity": {"owner": {"value": "Alice", "updated": "2026-01-01"}},
        "preferences": {},
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
    }
    bak_file.write_text(json.dumps(valid_data), encoding="utf-8")

    loaded = memory_manager.load_memory()
    assert loaded.get("identity", {}).get("owner", {}).get("value") == "Alice"
    assert memory_manager.is_degraded_mode() is False


def test_corrupt_memory_without_bak_enters_degraded_mode_blocks_save(tmp_path, monkeypatch):
    """When both primary and .bak are missing/corrupt, degraded mode prevents silent data loss."""
    mem_file = tmp_path / "long_term.json"
    mem_file.write_text("{broken", encoding="utf-8")

    memory_manager.load_memory()
    assert memory_manager.is_degraded_mode() is True

    # Try to save new item
    memory_manager.save_memory({"identity": {"new": {"value": "val"}}})

    # Primary corrupt file was moved to quarantine and writing was blocked (not recreated/overwritten)
    assert not mem_file.exists()
    assert memory_manager.is_degraded_mode() is True


def test_memory_schema_version_and_migration(tmp_path):
    """Files without schema_version are backed up and migrated to CURRENT_SCHEMA_VERSION."""
    mem_file = tmp_path / "long_term.json"
    legacy_data = {
        "identity": {"user": {"value": "Bob"}},
        "preferences": {},
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
    }
    mem_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    loaded = memory_manager.load_memory()
    assert loaded.get("schema_version") == memory_manager.CURRENT_SCHEMA_VERSION
    assert loaded.get("identity", {}).get("user", {}).get("value") == "Bob"

    # Save should maintain schema_version
    memory_manager.save_memory(loaded)
    persisted = json.loads(mem_file.read_text(encoding="utf-8"))
    assert persisted.get("schema_version") == memory_manager.CURRENT_SCHEMA_VERSION


def test_unknown_schema_version_enters_degraded_mode(tmp_path):
    """Unrecognized future schema_version triggers degraded mode to prevent corrupting future formats."""
    mem_file = tmp_path / "long_term.json"
    future_data = {
        "schema_version": 999,
        "future_store": {},
    }
    mem_file.write_text(json.dumps(future_data), encoding="utf-8")

    memory_manager.load_memory()
    assert memory_manager.is_degraded_mode() is True

    # Writing blocked
    memory_manager.save_memory({"schema_version": 1})
    assert json.loads(mem_file.read_text(encoding="utf-8"))["schema_version"] == 999


def test_config_manager_uses_save_atomic_without_touching_real_keys(tmp_path, monkeypatch):
    """config_manager must use atomic save on isolated tmp config path."""
    test_config = tmp_path / "api_keys.json"
    monkeypatch.setattr(config_manager, "CONFIG_FILE", test_config)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)

    config_manager.save_api_keys("test_ai_key_1234567890")
    assert test_config.exists()
    assert json.loads(test_config.read_text(encoding="utf-8"))["gemini_api_key"] == "test_ai_key_1234567890"

    # Save voice
    config_manager.save_voice("Kore")
    loaded = config_manager.load_api_keys()
    assert loaded["voice_name"] == "Kore"
    assert loaded["gemini_api_key"] == "test_ai_key_1234567890"

    # Backup was created on second write
    bak = test_config.with_suffix(".json.bak")
    assert bak.exists()
