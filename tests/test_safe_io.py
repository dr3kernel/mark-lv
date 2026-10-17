import os
import json
import pytest

from core import safe_io


def test_save_atomic_creates_file_and_backup(tmp_path):
    target = tmp_path / "test.json"
    data = {"name": "jarvis", "version": 1}

    # First save creates file
    safe_io.save_atomic(target, data, keep_backup=True)
    assert target.exists()
    assert json.loads(target.read_text(encoding="utf-8")) == data

    bak = target.with_suffix(".json.bak")
    assert not bak.exists()

    # Second save updates file and creates .bak
    data2 = {"name": "jarvis", "version": 2}
    safe_io.save_atomic(target, data2, keep_backup=True)
    assert json.loads(target.read_text(encoding="utf-8")) == data2
    assert bak.exists()
    assert json.loads(bak.read_text(encoding="utf-8")) == data


def test_save_atomic_crash_before_replace_preserves_original(tmp_path, monkeypatch):
    target = tmp_path / "important.json"
    data = {"status": "original"}
    safe_io.save_atomic(target, data)

    # Simulate crash right before os.replace
    def fake_replace(src, dst):
        raise OSError("Simulated crash/power loss before atomic replace")

    monkeypatch.setattr(os, "replace", fake_replace)

    with pytest.raises(OSError):
        safe_io.save_atomic(target, {"status": "new_corrupt_attempt"})

    # Original file must remain 100% intact
    assert json.loads(target.read_text(encoding="utf-8")) == data


def test_load_json_safe_rejects_empty_file(tmp_path):
    empty_file = tmp_path / "empty.json"
    empty_file.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="empty"):
        safe_io.load_json_safe(empty_file)


def test_load_json_safe_rejects_truncated_json(tmp_path):
    truncated = tmp_path / "truncated.json"
    truncated.write_text('{"user": "Alex", "profile": {"age": 30', encoding="utf-8")

    with pytest.raises(ValueError, match="JSON"):
        safe_io.load_json_safe(truncated)


def test_load_json_safe_rejects_binary_null_bytes(tmp_path):
    binary_file = tmp_path / "binary.json"
    binary_file.write_bytes(b'{"key": "val\x00corrupt"}')

    with pytest.raises(ValueError, match="Binary|null bytes"):
        safe_io.load_json_safe(binary_file)


def test_load_json_safe_rejects_oversized_file(tmp_path):
    big_file = tmp_path / "big.json"
    big_file.write_text('{"big": "data"}', encoding="utf-8")

    with pytest.raises(ValueError, match="exceeds maximum limit"):
        safe_io.load_json_safe(big_file, max_bytes=5)


def test_load_json_safe_rejects_extreme_nesting(tmp_path):
    nested_file = tmp_path / "nested.json"
    nested_data = {"a": {"b": {"c": {"d": {"e": 1}}}}}
    nested_file.write_text(json.dumps(nested_data), encoding="utf-8")

    with pytest.raises(ValueError, match="nesting depth"):
        safe_io.load_json_safe(nested_file, max_depth=3)


def test_load_json_safe_rejects_nan_and_infinity(tmp_path):
    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"value": NaN}', encoding="utf-8")

    with pytest.raises(ValueError, match="NaN|Infinity"):
        safe_io.load_json_safe(nan_file)

    inf_file = tmp_path / "inf.json"
    inf_file.write_text('{"value": Infinity}', encoding="utf-8")

    with pytest.raises(ValueError, match="NaN|Infinity"):
        safe_io.load_json_safe(inf_file)


def test_load_json_safe_rejects_duplicate_keys(tmp_path):
    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"key": 1, "key": 2}', encoding="utf-8")

    with pytest.raises(ValueError, match="Duplicate key"):
        safe_io.load_json_safe(dup_file)


def test_quarantine_moves_corrupt_file_with_timestamp(tmp_path):
    corrupt_file = tmp_path / "corrupt_data.json"
    corrupt_file.write_text("{broken", encoding="utf-8")

    quarantine_dir = tmp_path / "quarantine"
    quarantined = safe_io.quarantine(corrupt_file, quarantine_dir=quarantine_dir, reason="syntax error")

    assert not corrupt_file.exists()
    assert quarantined.exists()
    assert "corrupt_data" in quarantined.name
    assert quarantined.read_text(encoding="utf-8") == "{broken"


def test_validate_path_rejects_traversal_and_windows_reserved_names(tmp_path):
    base_dir = tmp_path / "safe_dir"
    base_dir.mkdir()

    # Traversal escaping base_dir
    with pytest.raises(ValueError, match="escapes base directory|traversal"):
        safe_io.validate_path(base_dir / ".." / "evil.json", base_dir=base_dir)

    # Windows reserved device names
    reserved_names = ["CON", "prn", "AUX", "NUL", "COM1", "LPT2"]
    for r in reserved_names:
        with pytest.raises(ValueError, match="reserved device name"):
            safe_io.validate_path(base_dir / f"{r}.json", base_dir=base_dir)
