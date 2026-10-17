import json

import memory.memory_manager as mm


def test_value_length_truncation():
    # Exactly 380 chars
    exact_val = "a" * 380
    assert mm._truncate_value(exact_val) == exact_val

    # More than 380 chars
    long_val = "b" * 450
    truncated = mm._truncate_value(long_val)
    assert len(truncated) == 381  # 380 chars + '…'
    assert truncated.endswith("…")
    assert truncated.startswith("b" * 380)


def test_update_memory_truncates_and_saves_to_tmp(tmp_path, monkeypatch):
    temp_memory_file = tmp_path / "long_term.json"
    monkeypatch.setattr(mm, "MEMORY_PATH", temp_memory_file)
    monkeypatch.setattr(mm, "_trim_notifier", None)

    long_note = "x" * 500
    update = {
        "notes": {
            "test_note": long_note
        }
    }
    updated = mm.update_memory(update)
    assert temp_memory_file.exists()

    entry = updated["notes"]["test_note"]
    assert len(entry["value"]) == 381
    assert entry["value"].endswith("…")

    # Read from disk to ensure saved correctly
    disk_data = json.loads(temp_memory_file.read_text(encoding="utf-8"))
    assert disk_data["notes"]["test_note"]["value"] == entry["value"]


def test_memory_trim_to_limit(tmp_path, monkeypatch):
    temp_memory_file = tmp_path / "long_term.json"
    monkeypatch.setattr(mm, "MEMORY_PATH", temp_memory_file)

    trim_notifications = []
    mm.set_trim_notifier(lambda msg: trim_notifications.append(msg))

    # Artificially set a low limit to test trimming behavior (120 chars)
    # An empty memory json structure is around 90 chars
    monkeypatch.setattr(mm, "MEMORY_MAX_CHARS", 120)

    memory_data = {
        "identity": {},
        "preferences": {
            "old_pref": {"value": "apples_long_preference_text_12345", "updated": "2024-01-01"},
            "newer_pref": {"value": "bananas_long_preference_text_67890", "updated": "2024-02-01"},
        },
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
    }

    initial_len = len(json.dumps(memory_data, ensure_ascii=False))
    assert initial_len > 120

    trimmed = mm._trim_to_limit(memory_data)
    # Check that oldest entry was dropped first
    assert "old_pref" not in trimmed["preferences"]
    assert len(json.dumps(trimmed, ensure_ascii=False)) <= 120
    assert len(trim_notifications) > 0
    assert "Memory full — forgot" in trim_notifications[0]
