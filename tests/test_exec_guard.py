import os
import sys
import time
import pytest
from unittest.mock import MagicMock, patch

from core import confirm
from actions.open_app import open_app, _launch_windows
from actions.dev_agent import (
    _open_vscode,
    _run_project,
    _install_dependencies,
)
from actions.code_helper import _run_file


@pytest.fixture(autouse=True)
def reset_confirm_state():
    """Ensure confirm state is clean before and after each test."""
    confirm._show_cb = None
    confirm._hide_cb = None
    confirm._log_cb = None
    with confirm._lock:
        confirm._pending = None
    yield
    confirm._show_cb = None
    confirm._hide_cb = None
    confirm._log_cb = None
    with confirm._lock:
        confirm._pending = None


# ── open_app tests ────────────────────────────────────────────────────────────

def test_open_app_refuses_unsafe_characters():
    """Verify any input with &, |, ;, <, >, ^, `, " is refused."""
    unsafe_inputs = [
        "calc & notepad",
        "calc | notepad",
        "calc; notepad",
        "calc < in.txt",
        "calc > out.txt",
        "calc ^ notepad",
        "calc `notepad`",
        'calc "notepad"',
    ]
    for inp in unsafe_inputs:
        res = open_app(parameters={"app_name": inp})
        assert "Refused unsafe application name" in res
        assert not _launch_windows(inp)


def test_open_app_uri_protocol(monkeypatch):
    """Verify 'spotify:' is accepted and calls os.startfile, while unsafe URIs are refused."""
    mock_startfile = MagicMock()
    monkeypatch.setattr(os, "startfile", mock_startfile, raising=False)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    # Valid URI
    assert _launch_windows("spotify:")
    mock_startfile.assert_called_once_with("spotify:")

    mock_startfile.reset_mock()

    # Unsafe URIs must be refused and NOT call os.startfile
    invalid_uris = [
        "spotify:&calc",
        "spotify:;calc",
        "spotify:|calc",
        "spotify:^calc",
        "spotify:`calc`",
        "spotify:calc>out",
        "http://example.com/test&evil",
    ]
    for uri in invalid_uris:
        assert not _launch_windows(uri)
        mock_startfile.assert_not_called()


def test_open_app_executable_shell_false(monkeypatch):
    """Verify resolved executables launch via Popen without shell=True."""
    mock_popen = MagicMock()
    monkeypatch.setattr("subprocess.Popen", mock_popen)
    monkeypatch.setattr("shutil.which", lambda cmd: r"C:\Windows\System32\notepad.exe" if "notepad" in cmd else None)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    assert _launch_windows("notepad")
    mock_popen.assert_called_once()
    args, kwargs = mock_popen.call_args
    assert args[0] == [r"C:\Windows\System32\notepad.exe"]
    assert kwargs.get("shell") is not True


# ── dev_agent._open_vscode tests ──────────────────────────────────────────────

def test_open_vscode_cmd_and_shell_false(monkeypatch, tmp_path):
    """Verify _open_vscode uses shell=False and ['cmd.exe', '/c', ...] for .cmd files."""
    calls = []

    def mock_popen(args, **kwargs):
        calls.append((args, kwargs))
        return MagicMock()

    monkeypatch.setattr("subprocess.Popen", mock_popen)
    monkeypatch.setattr(time, "sleep", lambda s: None)

    fake_dir = tmp_path / "my_project"
    _open_vscode(fake_dir)

    assert len(calls) > 0
    # First candidate is "code", which is not a .cmd
    assert calls[0][0] == ["code", str(fake_dir)]
    assert calls[0][1].get("shell") is False

    # Second candidate is a .cmd file, which must use cmd.exe /c
    # Run loop again forcing exception on first call to trigger candidate 2 (.cmd)
    calls.clear()
    first = True
    def mock_popen_fail_first(args, **kwargs):
        nonlocal first
        if first:
            first = False
            raise FileNotFoundError("code not found")
        calls.append((args, kwargs))
        return MagicMock()

    monkeypatch.setattr("subprocess.Popen", mock_popen_fail_first)
    _open_vscode(fake_dir)
    assert len(calls) > 0
    assert calls[0][0][0] == "cmd.exe"
    assert calls[0][0][1] == "/c"
    assert calls[0][0][2].endswith(".cmd")
    assert calls[0][0][3] == str(fake_dir)
    assert calls[0][1].get("shell") is False


# ── dev_agent._run_project tests ──────────────────────────────────────────────

def test_run_project_unsafe_and_allowlist(tmp_path):
    """Verify disallowed commands and unsafe characters are refused."""
    # Unsafe characters
    res = _run_project("python main.py & calc", tmp_path)
    assert "Refused unsafe command" in res

    # Commands outside allowlist (python, py, node, npm, npx)
    for disallowed in ["bash script.sh", "cmd.exe /c dir", "powershell -File test.ps1", "calc.exe"]:
        res = _run_project(disallowed, tmp_path)
        assert "not in allowed list" in res


def test_run_project_gate_without_hud(tmp_path):
    """When HUD is not bound, _run_project refuses without executing."""
    confirm._show_cb = None
    with patch("subprocess.run") as mock_sub:
        res = _run_project("python main.py", tmp_path)
        assert "I cannot confirm" in res
        mock_sub.assert_not_called()


def test_run_project_gate_with_hud_and_resolve(tmp_path):
    """With HUD bound, returns [CONFIRMATION_PENDING], and executes on resolve(True)."""
    shown = []
    hidden = []
    confirm.bind(
        show=lambda t, d: shown.append((t, d)),
        hide=lambda: hidden.append(True)
    )

    with patch("subprocess.run") as mock_sub:
        mock_sub.return_value = MagicMock(returncode=0, stdout="Success output", stderr="")

        res = _run_project("python main.py", tmp_path)
        assert res.startswith("[CONFIRMATION_PENDING]")
        assert len(shown) == 1
        assert "Run python in" in shown[0][0]
        # Command and directory must be in detail
        assert sys.executable in shown[0][1]
        assert str(tmp_path) in shown[0][1]

        # Subprocess has not been called yet
        mock_sub.assert_not_called()

        # User confirms on HUD
        confirm.resolve(True)
        # Give worker thread a moment to run
        time.sleep(0.3)

        mock_sub.assert_called_once()
        call_args = mock_sub.call_args[0][0]
        assert call_args[0] == sys.executable
        assert call_args[1] == "main.py"


# ── dev_agent._install_dependencies tests ────────────────────────────────────

def test_install_dependencies_regex_validation(tmp_path):
    """Verify package names are validated with PEP 508 regex."""
    invalid_pkgs = [
        "requests; rm -rf /",
        "requests & calc",
        "flask | dir",
        "pkg`whoami`",
        "bad name",
    ]
    for bad in invalid_pkgs:
        res = _install_dependencies([bad], tmp_path)
        assert "Refused invalid package name" in res


def test_install_dependencies_gate(tmp_path):
    """Verify package installation passes through confirm gate."""
    # Mock pip show returning 1 (not installed)
    with patch("subprocess.run") as mock_sub:
        mock_sub.return_value = MagicMock(returncode=1, stdout="", stderr="")

        # 1. Without HUD bound
        confirm._show_cb = None
        res_no_hud = _install_dependencies(["fakepackage>=1.0"], tmp_path)
        assert "I cannot confirm" in res_no_hud

        # 2. With HUD bound
        shown = []
        confirm.bind(show=lambda t, d: shown.append((t, d)), hide=lambda: None)

        res_hud = _install_dependencies(["fakepackage>=1.0"], tmp_path)
        assert res_hud.startswith("[CONFIRMATION_PENDING]")
        assert len(shown) == 1
        assert "pip install" in shown[0][1]
        assert str(tmp_path) in shown[0][1]


# ── code_helper._run_file tests ──────────────────────────────────────────────

def test_code_helper_run_file_unsafe_and_gate(tmp_path):
    """Verify _run_file checks unsafe characters and uses confirm gate."""
    # Unsafe path
    bad_path = tmp_path / "test&calc.py"
    res = _run_file(bad_path, [], 30)
    assert "Refused unsafe file path" in res

    # Unsafe arg
    good_path = tmp_path / "test.py"
    res_arg = _run_file(good_path, ["arg1", "arg2;calc"], 30)
    assert "Refused unsafe argument" in res_arg

    # Without HUD bound
    confirm._show_cb = None
    with patch("subprocess.run") as mock_sub:
        res_no_hud = _run_file(good_path, [], 30)
        assert "I cannot confirm" in res_no_hud
        mock_sub.assert_not_called()

    # With HUD bound
    shown = []
    confirm.bind(show=lambda t, d: shown.append((t, d)), hide=lambda: None)

    with patch("subprocess.run") as mock_sub:
        mock_sub.return_value = MagicMock(returncode=0, stdout="Hello from test", stderr="")
        res_hud = _run_file(good_path, ["--flag"], 30)
        assert res_hud.startswith("[CONFIRMATION_PENDING]")
        assert len(shown) == 1
        assert str(good_path) in shown[0][1]
        assert str(tmp_path) in shown[0][1]

        mock_sub.assert_not_called()

        confirm.resolve(True)
        time.sleep(0.3)
        mock_sub.assert_called_once()
