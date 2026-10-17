"""
tests/test_package_check.py — Unit and regression tests for packaging safety scanner (scripts/check_package.py).
Ensures secrets and transient/runtime files are barred from package distribution without ever leaking secrets in output.
"""

import sys
import subprocess
from pathlib import Path


def test_check_package_clean_directory(tmp_path):
    """A clean directory structure with safe source files must pass packaging checks."""
    import scripts.check_package as check_package

    repo_dir = tmp_path / "clean_repo"
    repo_dir.mkdir()
    (repo_dir / "main.py").write_text("print('hello world')", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Project Documentation", encoding="utf-8")
    (repo_dir / ".gitignore").write_text("*.pyc\n__pycache__/\n", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is True, f"Expected success on clean directory, got violations: {violations}"
    assert len(violations) == 0


def test_check_package_detects_google_api_key_without_leaking(tmp_path):
    """
    Files containing Google API keys (pattern AIza...) must fail the check.
    The secret value itself must NEVER be printed or exposed in violation messages.
    """
    import scripts.check_package as check_package

    repo_dir = tmp_path / "leaked_repo"
    repo_dir.mkdir()
    fake_secret = "AIzaSy" + "A" * 33
    leak_file = repo_dir / "leaked_credentials.py"
    leak_file.write_text(f'API_KEY = "{fake_secret}"', encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is False
    assert len(violations) >= 1

    # Check that file path is reported, but NEVER the secret value
    violation_texts = " ".join(v["message"] for v in violations)
    assert "leaked_credentials.py" in violation_texts
    assert fake_secret not in violation_texts, "Secret value leaked in violation text!"

    # Test CLI invocation
    res = subprocess.run(
        [sys.executable, str(Path(check_package.__file__).resolve()), str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    assert "leaked_credentials.py" in res.stdout or "leaked_credentials.py" in res.stderr
    assert fake_secret not in res.stdout, "Secret leaked in CLI stdout!"
    assert fake_secret not in res.stderr, "Secret leaked in CLI stderr!"


def test_check_package_detects_bearer_token_without_leaking(tmp_path):
    """Files containing Authorization: Bearer tokens must fail without leaking."""
    import scripts.check_package as check_package

    repo_dir = tmp_path / "token_repo"
    repo_dir.mkdir()
    fake_token = "Bearer ya29.a0AfH6SMD_EXAMPLE_TOKEN_FOR_TESTING_PURPOSES"
    auth_file = repo_dir / "headers.txt"
    auth_file.write_text(f"Authorization: {fake_token}", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is False
    assert len(violations) >= 1

    violation_texts = " ".join(v["message"] for v in violations)
    assert "headers.txt" in violation_texts
    assert fake_token not in violation_texts


def test_check_package_flags_banned_files(tmp_path):
    """
    Files that must never be packaged (api_keys.json with keys, logs, quarantine,
    plugin_trust.json, memory backups, long_term.json) must be flagged.
    """
    import scripts.check_package as check_package

    repo_dir = tmp_path / "banned_repo"
    repo_dir.mkdir()

    banned_files = [
        ("config/api_keys.json", '{"gemini_api_key": "some_key"}'),
        ("logs/app.log", "2026-10-17 log data"),
        ("quarantine/corrupt.json", "corrupt data"),
        ("config/plugin_trust.json", '{"hash": "abc"}'),
        ("memory/long_term.json.bak", '{"identity": {}}'),
        ("memory/long_term.json.enc", 'ENCRYPTED_BYTES'),
        ("memory/long_term.json", '{"identity": {"name": {"value": "RealUser"}}}'),
    ]

    for rel_path, content in banned_files:
        f = repo_dir / rel_path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is False
    assert len(violations) >= len(banned_files)

    flagged_paths = [v["path"].replace("\\", "/") for v in violations]
    for rel_path, _ in banned_files:
        assert any(rel_path in p for p in flagged_paths), f"Banned file '{rel_path}' was not flagged!"


def test_check_package_respects_gitignore(tmp_path):
    """
    Files matched by .gitignore must NOT trigger violations because they won't be packaged.
    """
    import scripts.check_package as check_package

    repo_dir = tmp_path / "gitignored_repo"
    repo_dir.mkdir()

    # Define .gitignore that excludes logs/ and quarantine/
    (repo_dir / ".gitignore").write_text(
        "logs/\nquarantine/\n*.bak\n", encoding="utf-8"
    )

    # Place forbidden files inside ignored paths
    logs_dir = repo_dir / "logs"
    logs_dir.mkdir()
    (logs_dir / "app.log").write_text("log data", encoding="utf-8")

    quarantine_dir = repo_dir / "quarantine"
    quarantine_dir.mkdir()
    (quarantine_dir / "bad.json").write_text("bad data", encoding="utf-8")

    (repo_dir / "temp.bak").write_text("backup data", encoding="utf-8")

    # Place one clean file
    (repo_dir / "main.py").write_text("print('clean')", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is True, f"Files ignored by .gitignore should not be flagged: {violations}"
    assert len(violations) == 0
