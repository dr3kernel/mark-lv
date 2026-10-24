"""
Test suite for actions/computer_settings.py initialization and safe mocking.

Ensures:
1. Successful initialization assigns the pyautogui dependency properly.
2. Import/initialization failure results in controlled error, not unhandled AttributeError.
3. Tool entrypoint guarantees dependency initialization attempt before use.
4. Actions using press/hotkey/scroll forward calls to mock without touching real OS.
5. Non-Windows platform paths behave predictably without regressions.
6. Repeated initialization calls are idempotent and thread-safe.
"""

import sys
import threading
from unittest.mock import MagicMock
import pytest


def test_successful_initialization_sets_pyautogui_and_flag(monkeypatch):
    """Verify that _ensure_pyautogui assigns the module and marks _PYAUTOGUI as True."""
    import actions.computer_settings as cs

    fake_pag = MagicMock()
    # Reset internal flags
    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", None)

    # Monkeypatch the import mechanism inside _ensure_pyautogui
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pag)

    assert cs._ensure_pyautogui() is True
    assert cs.pyautogui is fake_pag
    assert cs._PYAUTOGUI is True


def test_failed_import_yields_controlled_false_and_clean_state(monkeypatch):
    """Verify that if pyautogui is unavailable, _ensure_pyautogui returns False cleanly."""
    import actions.computer_settings as cs

    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", None)

    # Force import to fail
    def fail_import(name, *args, **kwargs):
        if name == "pyautogui":
            raise ImportError("Simulated missing pyautogui")
        return __import__(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fail_import)

    assert cs._ensure_pyautogui() is False
    assert cs.pyautogui is None
    assert cs._PYAUTOGUI is False


def test_volume_up_with_mocked_pyautogui_calls_press_volumeup_5_times(monkeypatch):
    """Verify volume_up invokes press('volumeup') exactly 5 times on the mock without real OS effect."""
    import actions.computer_settings as cs

    mock_pag = MagicMock()
    monkeypatch.setattr(cs, "_OS", "Windows")
    monkeypatch.setattr(cs, "pyautogui", mock_pag)
    monkeypatch.setattr(cs, "_PYAUTOGUI", True)

    cs.volume_up()

    assert mock_pag.press.call_count == 5
    mock_pag.press.assert_called_with("volumeup")


def test_volume_up_when_pyautogui_unavailable_raises_runtime_error_not_attribute_error(monkeypatch):
    """Verify volume_up raises descriptive RuntimeError rather than NoneType AttributeError when missing."""
    import actions.computer_settings as cs

    monkeypatch.setattr(cs, "_OS", "Windows")
    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", False)

    with pytest.raises(RuntimeError) as exc_info:
        cs.volume_up()

    assert "pyautogui não está disponível" in str(exc_info.value)


def test_computer_settings_entrypoint_handles_volume_up_safely_with_mock(monkeypatch):
    """Verify computer_settings tool entrypoint executes volume_up cleanly via mock."""
    import actions.computer_settings as cs

    mock_pag = MagicMock()
    monkeypatch.setattr(cs, "_OS", "Windows")
    monkeypatch.setattr(cs, "pyautogui", mock_pag)
    monkeypatch.setattr(cs, "_PYAUTOGUI", True)
    # Mock volume_get to prevent pycaw COM calls
    monkeypatch.setattr(cs, "volume_get", lambda: 50)

    result = cs.computer_settings(parameters={"action": "volume_up"})

    assert "Done: volume_up." in result
    assert mock_pag.press.call_count == 5


def test_computer_settings_entrypoint_reports_clean_error_when_pyautogui_missing(monkeypatch):
    """Verify tool entrypoint returns handled failure message instead of unhandled exception."""
    import actions.computer_settings as cs

    monkeypatch.setattr(cs, "_OS", "Windows")
    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", False)
    monkeypatch.setattr(cs, "volume_get", lambda: 50)

    result = cs.computer_settings(parameters={"action": "volume_up"})

    assert "Action failed (volume_up)" in result
    assert "NoneType" not in result
    assert "pyautogui não está disponível" in result


def test_non_windows_mobile_path_returns_clear_unavailability(monkeypatch):
    """Verify non-Windows platform without GUI reports mobile unavailability gracefully."""
    import actions.computer_settings as cs

    monkeypatch.setattr(cs, "_OS", "Linux")
    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", False)

    result = cs.computer_settings(parameters={"action": "volume_up"})

    assert "indisponível no celular" in result


def test_repeated_and_concurrent_initialization_is_idempotent(monkeypatch):
    """Verify multiple concurrent calls to _ensure_pyautogui are thread-safe and idempotent."""
    import actions.computer_settings as cs

    mock_pag = MagicMock()
    monkeypatch.setattr(cs, "pyautogui", None)
    monkeypatch.setattr(cs, "_PYAUTOGUI", None)
    monkeypatch.setitem(sys.modules, "pyautogui", mock_pag)

    results = []

    def worker():
        res = cs._ensure_pyautogui()
        results.append(res)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(r is True for r in results)
    assert len(results) == 10
    assert cs.pyautogui is mock_pag
    assert cs._PYAUTOGUI is True
