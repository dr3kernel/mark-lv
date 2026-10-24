"""
tests/test_audit_fixes.py — Regression tests for Etapa 6.1b audit fixes:
1. .gitignore contains quarantine/, plugin_trust.json, memory backups, logs/.
2. actions/file_controller.read_file bounded I/O (no unbounded read_text()).
3. actions/desktop.py sandbox excludes winreg.
4. actions/dev_agent._open_vscode does not dispatch via cmd.exe.
5. actions/computer_settings.py Linux brightness does not use shell=True.
6. actions/browser_control.py validates URL schemes (http/https only) before opening.
7. memory_manager quarantine uses typed exceptions (CorruptedDataError vs InvalidPasswordError).
"""

from pathlib import Path
import subprocess


def test_gitignore_contains_quarantine_and_backups():
    """Verify that .gitignore excludes quarantine, plugin trust, logs, and memory backups."""
    repo_root = Path(__file__).resolve().parent.parent
    gitignore_path = repo_root / ".gitignore"
    assert gitignore_path.exists(), ".gitignore file must exist"

    content = gitignore_path.read_text(encoding="utf-8")
    lines = [line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]

    required_rules = [
        "quarantine/",
        "config/plugin_trust.json",
        "plugin_trust.json",
        "memory/*.bak*",
        "memory/*.pre_encrypt.bak",
        "memory/*.enc",
        "memory/briefing_cache.json",
        "logs/",
    ]

    for rule in required_rules:
        assert rule in lines, f"Missing required rule in .gitignore: '{rule}'"


def test_read_file_bounded_io_never_loads_entire_file_to_ram(tmp_path, monkeypatch):
    """
    actions/file_controller.read_file must read bounded chunks using open() + read(max_chars),
    never loading the entire file via read_text() to prevent OOM on large files.
    """
    from actions import file_controller

    test_file = tmp_path / "sample_large.txt"
    # Write 10,000 characters
    test_file.write_text("A" * 10_000, encoding="utf-8")

    # Monkeypatch read_text on Path to fail if invoked, ensuring bounded read is used
    def forbidden_read_text(*args, **kwargs):
        raise AssertionError("read_text() was called! read_file must use bounded open() + read(max_chars).")

    monkeypatch.setattr(Path, "read_text", forbidden_read_text)
    monkeypatch.setattr(file_controller, "_is_safe_path", lambda p: True)

    result = file_controller.read_file(str(test_file), max_chars=500)
    assert len(result) >= 500
    assert result.startswith("A" * 500)
    assert "Truncated" in result


def test_desktop_sandbox_excludes_winreg():
    """actions/desktop._build_sandbox must NOT expose winreg."""
    from actions import desktop

    sandbox = desktop._build_sandbox()
    assert "winreg" not in sandbox, "winreg must not be exposed in desktop sandbox"


def test_open_vscode_no_cmd_exe_resolution(tmp_path, monkeypatch):
    """
    actions/dev_agent._open_vscode must resolve real Code.exe directly,
    never delegating to cmd.exe /c or executing .cmd scripts.
    """
    from actions import dev_agent

    fake_project = tmp_path / "project"
    fake_project.mkdir()

    # 1. Negative case: When no Code.exe is found, _open_vscode must return False and not invoke anything
    monkeypatch.setattr(dev_agent, "_find_vscode_executable", lambda: None)
    negative_calls = []

    def mock_popen_negative(args, **kwargs):
        negative_calls.append((args, kwargs))
        class DummyProcess:
            pass
        return DummyProcess()

    monkeypatch.setattr(subprocess, "Popen", mock_popen_negative)
    result_neg = dev_agent._open_vscode(fake_project)
    assert result_neg is False
    assert len(negative_calls) == 0, "_open_vscode must not spawn any process when Code.exe is missing"

    # 2. Positive case: When Code.exe is found, must invoke with shell=False and binary directly
    fake_code_exe = tmp_path / "Code.exe"
    fake_code_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(dev_agent, "_find_vscode_executable", lambda: fake_code_exe)

    positive_calls = []

    def mock_popen_positive(args, **kwargs):
        positive_calls.append((args, kwargs))
        class DummyProcess:
            pass
        return DummyProcess()

    monkeypatch.setattr(subprocess, "Popen", mock_popen_positive)
    monkeypatch.setattr(dev_agent.time, "sleep", lambda s: None)

    result_pos = dev_agent._open_vscode(fake_project)
    assert result_pos is True
    assert len(positive_calls) == 1
    args, kwargs = positive_calls[0]
    assert kwargs.get("shell") is False, "Popen must use shell=False"
    assert args == [str(fake_code_exe), str(fake_project)]
    cmd_str = " ".join(str(a).lower() for a in args)
    assert "cmd.exe" not in cmd_str, f"_open_vscode must never execute cmd.exe, found: {args}"
    assert not any(str(a).lower().endswith(".cmd") for a in args), f"Found .cmd script call: {args}"


def test_computer_settings_brightness_linux_no_shell_true(monkeypatch):
    """actions/computer_settings brightness adjustments on Linux must not use shell=True."""
    from actions import computer_settings

    calls = []

    def mock_run(args, **kwargs):
        calls.append((args, kwargs))
        class DummyCompleted:
            # brightnessctl not installed -> trigger xrandr fallback branch
            returncode = 1 if isinstance(args, list) and "which" in args else 0
            stdout = "Screen 0:\neDP-1 connected primary 1920x1080+0+0\n\tBrightness: 0.50\n"
            stderr = ""
        return DummyCompleted()

    monkeypatch.setattr(computer_settings, "_OS", "Linux")
    monkeypatch.setattr(subprocess, "run", mock_run)

    # Trigger brightness_up and brightness_down
    try:
        computer_settings.brightness_up()
        computer_settings.brightness_down()
    except Exception:
        pass

    for args, kwargs in calls:
        assert kwargs.get("shell") is not True, f"subprocess.run invoked with shell=True: args={args}, kwargs={kwargs}"


def test_browser_control_refuses_unsafe_url_schemes():
    """actions/browser_control._open_native must reject URLs with schemes other than http and https."""
    from actions import browser_control

    unsafe_urls = [
        "file:///C:/Windows/System32/calc.exe",
        "javascript:alert(1)",
        "calc:something",
        "powershell:something",
        "data:text/html,<html></html>",
    ]

    for u in unsafe_urls:
        resp = browser_control._open_native(url=u, browser_name=None)
        assert "refused unsafe url scheme" in resp.lower() or "only http and https" in resp.lower(), (
            f"Expected refusal for unsafe scheme '{u}', but got: {resp}"
        )


def test_memory_quarantine_typed_exception_corrupted_vs_wrong_password(tmp_path, monkeypatch):
    """
    memory_manager.load_memory must use typed exceptions from core/crypto_store:
    - CorruptedDataError triggers quarantine.
    - InvalidPasswordError enters degraded mode WITHOUT quarantining the valid encrypted file.
    """
    from core import crypto_store
    from memory import memory_manager
    from core import safe_io

    # Check that typed exceptions exist in core/crypto_store
    assert hasattr(crypto_store, "CorruptedDataError"), "crypto_store must define CorruptedDataError"
    assert hasattr(crypto_store, "InvalidPasswordError"), "crypto_store must define InvalidPasswordError"

    mem_file = tmp_path / "memory" / "long_term.json"
    mem_file.parent.mkdir(parents=True)
    quarantine_dir = tmp_path / "quarantine"
    quarantine_dir.mkdir(parents=True)

    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)
    monkeypatch.setattr(safe_io, "QUARANTINE_DIR", quarantine_dir)

    # 1. Check CorruptedDataError -> MUST quarantine
    sample_data = {"schema_version": 1, "identity": {"name": {"value": "Test"}}}
    password = "CorrectMasterPassword123"
    enc_bytes = crypto_store.encrypt_memory(sample_data, password)

    # Tamper payload
    tampered_bytes = bytearray(enc_bytes)
    tampered_bytes[-10] ^= 0xFF
    mem_file.write_bytes(bytes(tampered_bytes))

    crypto_store.set_session_master_password(password)

    memory_manager.load_memory()
    assert memory_manager.is_degraded_mode()
    quarantined = list(quarantine_dir.glob("*"))
    assert len(quarantined) >= 1, "Corrupted file must be moved to quarantine"

    # 2. Check InvalidPasswordError on valid file -> MUST NOT quarantine
    # Write valid encrypted file back
    mem_file.write_bytes(enc_bytes)
    # Clear quarantine directory
    for f in quarantine_dir.glob("*"):
        f.unlink()

    # Set wrong password
    crypto_store.set_session_master_password("WrongPassword999")

    memory_manager.load_memory()
    assert memory_manager.is_degraded_mode()
    assert mem_file.exists(), "Valid encrypted file must remain in place on wrong password"
    assert len(list(quarantine_dir.glob("*"))) == 0, "Valid encrypted file must NOT be quarantined on wrong password"


def test_dev_agent_file_path_traversal_prevention(tmp_path):
    """
    actions/dev_agent._safe_project_file_path must strictly confine file operations
    within project_dir, preventing path traversal and external file writes.
    """
    from actions.dev_agent import _safe_project_file_path, _write_file
    import pytest

    project_dir = tmp_path / "project_root"
    project_dir.mkdir()

    external_dir = tmp_path / "external_zone"
    external_dir.mkdir()
    external_canary = external_dir / "canary.txt"
    external_canary.write_text("ORIGINAL_CANARY", encoding="utf-8")

    # 1. Traversal relative paths must raise PermissionError
    escape_candidates = [
        "../evil.py",
        "../../evil.py",
        "sub/../../evil.py",
        "sub/../..",
    ]
    for esc in escape_candidates:
        with pytest.raises(PermissionError):
            _safe_project_file_path(project_dir, esc)

    # 2. External absolute paths must raise PermissionError
    abs_candidates = [
        str(external_canary),
        "C:/Windows/System32/drivers/etc/hosts",
        "/etc/passwd",
    ]
    for abs_path in abs_candidates:
        with pytest.raises(PermissionError):
            _safe_project_file_path(project_dir, abs_path)

    # 3. Invalid / empty / root paths must be rejected
    with pytest.raises(ValueError):
        _safe_project_file_path(project_dir, "")
    with pytest.raises(ValueError):
        _safe_project_file_path(project_dir, "test\x00.py")
    with pytest.raises(PermissionError):
        _safe_project_file_path(project_dir, ".")

    # 4. Legitimate relative paths inside project_dir must be accepted
    legit_file = _safe_project_file_path(project_dir, "main.py")
    assert legit_file == (project_dir / "main.py").resolve()
    assert legit_file.is_relative_to(project_dir.resolve())

    legit_sub = _safe_project_file_path(project_dir, "utils/helpers.py")
    assert legit_sub == (project_dir / "utils" / "helpers.py").resolve()
    assert legit_sub.is_relative_to(project_dir.resolve())

    legit_nested = _safe_project_file_path(project_dir, "core/sub/module.py")
    assert legit_nested == (project_dir / "core" / "sub" / "module.py").resolve()
    assert legit_nested.is_relative_to(project_dir.resolve())

    # 5. End-to-end: _write_file must reject path traversal before calling model
    # and MUST NOT overwrite or create files in external_dir
    file_info_evil = {"path": "../external_zone/canary.txt"}
    with pytest.raises(PermissionError):
        _write_file(
            file_info=file_info_evil,
            project_description="Test",
            all_files=[file_info_evil],
            language="python",
            project_dir=project_dir,
            already_written={},
        )
    # Canary must be untouched
    assert external_canary.read_text(encoding="utf-8") == "ORIGINAL_CANARY"

