from pathlib import Path
import pytest
from unittest.mock import patch

import actions.dev_agent as dev_agent
import actions.code_helper as code_helper
from core import confirm


@pytest.fixture(autouse=True)
def setup_confirm():
    """Wire confirm to dummy callbacks for tests."""
    confirm.bind(show=lambda t, d: None, hide=lambda: None, log=lambda m: None)
    with confirm._lock:
        confirm._pending = None
    yield
    with confirm._lock:
        confirm._pending = None
    confirm._show_cb = None
    confirm._hide_cb = None
    confirm._log_cb = None


def test_open_vscode_refuses_cmd_metacharacters():
    """_open_vscode must reject project paths containing cmd metacharacters."""
    unsafe_chars = ['&', '^', '%', '!', '|', '<', '>', '"', '`', '\n']
    for char in unsafe_chars:
        unsafe_dir = Path(f"C:/fake_projects/app{char}evil")
        with patch("subprocess.Popen") as mock_popen:
            result = dev_agent._open_vscode(unsafe_dir)
            assert result is False, f"Expected _open_vscode to refuse path with '{char}', but returned {result}"
            assert not mock_popen.called, f"subprocess.Popen was unexpectedly called for path with '{char}'"


def test_run_project_refuses_inline_code_flags(tmp_path):
    """_run_project must reject python -c and node -e/--eval/-p/--print."""
    # Python -c
    res_py = dev_agent._run_project('python -c "print(1)"', tmp_path)
    assert "Refused" in res_py
    assert "-c" in res_py

    # Node -e / --eval / -p / --print
    for flag in ["-e", "--eval", "-p", "--print"]:
        res_node = dev_agent._run_project(f'node {flag} "console.log(1)"', tmp_path)
        assert "Refused" in res_node


def test_run_project_python_module_allowlist(tmp_path):
    """python -m must only allow pip and venv."""
    # Disallowed module
    res_disallowed = dev_agent._run_project("python -m http.server", tmp_path)
    assert "Refused" in res_disallowed

    # Allowed module (pip)
    res_pip = dev_agent._run_project("python -m pip install requests", tmp_path)
    assert "[CONFIRMATION_PENDING]" in res_pip


def test_run_project_refuses_script_outside_project_dir(tmp_path):
    """Scripts executed with python or node must resolve inside project_dir."""
    # Python script outside
    res_py = dev_agent._run_project("python ../outside.py", tmp_path)
    assert "Refused" in res_py

    # Node script outside
    res_node = dev_agent._run_project("node ../outside.js", tmp_path)
    assert "Refused" in res_node


def test_run_project_refuses_npx_without_no_install(tmp_path):
    """npx must be refused unless --no-install is provided."""
    # Arbitrary npx
    res_unsafe = dev_agent._run_project("npx cowsay hello", tmp_path)
    assert "Refused" in res_unsafe
    assert "--no-install" in res_unsafe

    # Allowed npx
    res_safe = dev_agent._run_project("npx --no-install prettier --check .", tmp_path)
    assert "[CONFIRMATION_PENDING]" in res_safe


def test_run_project_handles_quoted_arguments_with_spaces(tmp_path):
    """Quoted arguments with spaces must be preserved as single arguments."""
    script_file = tmp_path / "main.py"
    script_file.write_text("print('ok')", encoding="utf-8")

    captured_request = {}

    def fake_request(key, title, detail, run):
        captured_request["key"] = key
        captured_request["title"] = title
        captured_request["detail"] = detail
        return "[CONFIRMATION_PENDING]"

    with patch.object(confirm, "request", side_effect=fake_request):
        res = dev_agent._run_project('python main.py --title "My Cool App" --count 5', tmp_path)
        assert res == "[CONFIRMATION_PENDING]"
        assert "Command: " in captured_request["detail"]
        assert "My Cool App" in captured_request["detail"]


def test_sanitize_project_name_and_confinement(tmp_path, monkeypatch):
    """Project names must be sanitized and confined to PROJECTS_DIR."""
    projects_dir = tmp_path / "JarvisProjects"
    projects_dir.mkdir()
    monkeypatch.setattr(dev_agent, "PROJECTS_DIR", projects_dir)

    # Function to sanitize and resolve project dir
    def get_safe_dir(name):
        return dev_agent._sanitize_project_dir(name)

    # Normal name
    p1 = get_safe_dir("My-App_1.0")
    assert p1.name == "My-App_1.0"
    assert p1.parent == projects_dir

    # Traversal name
    p2 = get_safe_dir("../../outside_app")
    assert p2.parent == projects_dir or p2 == projects_dir / "jarvis_project"
    assert ".." not in str(p2)
    assert p2.resolve().is_relative_to(projects_dir.resolve())


def test_confirm_detail_full_command_and_directory(tmp_path):
    """confirm.request detail must display the full command and directory without truncation."""
    py_file = tmp_path / "test_app.py"
    py_file.write_text("print(1)", encoding="utf-8")

    captured = {}

    def fake_req(key, title, detail, run):
        captured["detail"] = detail
        return "[CONFIRMATION_PENDING]"

    with patch.object(confirm, "request", side_effect=fake_req):
        code_helper._run_file(py_file, args=["--arg1", "value1", "--arg2", "value2"], timeout=10)
        detail = captured.get("detail", "")
        assert f"Directory: {tmp_path}" in detail
        assert "test_app.py" in detail
        assert "--arg1 value1 --arg2 value2" in detail
