"""
tests/test_package_check.py — Unit and regression tests for packaging safety scanner (scripts/check_package.py)
and clean exporter (scripts/export_clean.py).

Ensures secrets, personal data, and transient/runtime files are barred from package
distribution without ever leaking secrets in output or test logs.
"""

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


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
        ("memory/long_term.json.enc", "ENCRYPTED_BYTES"),
        ("memory/long_term.json", '{"identity": {"name": {"value": "RealUser"}}}'),
        ("memory/briefing_cache.json", '{"weather": {}}'),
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
    Non-sensitive files matched by .gitignore must NOT trigger violations.
    """
    import scripts.check_package as check_package

    repo_dir = tmp_path / "gitignored_repo"
    repo_dir.mkdir()

    # Define .gitignore that excludes harmless temporary files and build scratch
    (repo_dir / ".gitignore").write_text(
        "build_scratch/\n*.tmp\nnotes.txt\n", encoding="utf-8"
    )

    scratch_dir = repo_dir / "build_scratch"
    scratch_dir.mkdir()
    (scratch_dir / "scratch.py").write_text("print('scratch')", encoding="utf-8")
    (repo_dir / "cache.tmp").write_text("cache data", encoding="utf-8")
    (repo_dir / "notes.txt").write_text("meeting notes", encoding="utf-8")

    # Place one clean file
    (repo_dir / "main.py").write_text("print('clean')", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is True, f"Files ignored by .gitignore should not be flagged: {violations}"
    assert len(violations) == 0


@pytest.mark.parametrize("rel_path", [
    "config/api_keys.json",
    "config/api_keys.json.bak",
    "api_keys_prod.json",
    "config/certs/jarvis.key",
    "server.key",
    "certs/server.pem",
    "cert.pem",
    "config/certs/jarvis.crt",
    "memory/long_term.json",
    "memory/long_term.json.bak",
    "memory/long_term.json.enc",
    "logs/jarvis.log",
    "debug.log",
    "token.json",
    "token_gmail.json",
    "client_secret.json",
    "client_secret_oauth.json",
    ".env",
    ".env.local",
    "whatsapp_web/session.dat",
    "config/whatsapp_web/auth.json",
    "plugin_trust.json",
    "config/plugin_trust.json",
])
def test_check_package_detects_each_sensitive_type_in_directory(tmp_path, rel_path):
    """Every sensitive pattern must be detected and cause scan_directory to fail."""
    import scripts.check_package as check_package

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "main.py").write_text("print('hello')", encoding="utf-8")

    f = repo_dir / rel_path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("DUMMY_SAFE_CONTENT", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is False
    assert len(violations) >= 1
    flagged_paths = [v["path"].replace("\\", "/") for v in violations]
    norm_rel = rel_path.replace("\\", "/")
    assert any(norm_rel in p or Path(norm_rel).name in p for p in flagged_paths)


@pytest.mark.parametrize("rel_path", [
    "config/api_keys.json",
    "config/api_keys.json.bak",
    "api_keys_prod.json",
    "config/certs/jarvis.key",
    "server.key",
    "certs/server.pem",
    "cert.pem",
    "config/certs/jarvis.crt",
    "memory/long_term.json",
    "memory/long_term.json.bak",
    "memory/long_term.json.enc",
    "logs/jarvis.log",
    "debug.log",
    "token.json",
    "token_gmail.json",
    "client_secret.json",
    "client_secret_oauth.json",
    ".env",
    ".env.local",
    "whatsapp_web/session.dat",
    "config/whatsapp_web/auth.json",
    "plugin_trust.json",
    "config/plugin_trust.json",
])
def test_check_package_detects_each_sensitive_type_in_zip(tmp_path, rel_path):
    """Every sensitive pattern must be detected inside a zip archive and cause scan_zip to fail."""
    import scripts.check_package as check_package

    zip_file_path = tmp_path / "test_package.zip"
    with zipfile.ZipFile(zip_file_path, "w") as zf:
        zf.writestr("main.py", "print('hello')")
        zf.writestr(rel_path, "DUMMY_SAFE_CONTENT")

    success, violations = check_package.scan_zip(zip_file_path)
    assert success is False
    assert len(violations) >= 1
    flagged_paths = [v["path"].replace("\\", "/") for v in violations]
    norm_rel = rel_path.replace("\\", "/")
    assert any(norm_rel in p or Path(norm_rel).name in p for p in flagged_paths)


def test_export_clean_passes_and_excludes_sensitive_files(tmp_path):
    """
    export_clean creates a clean zip that passes validation and excludes all secrets,
    memory, logs, backups, and caches present in the source directory.
    """
    import scripts.check_package as check_package
    import scripts.export_clean as export_clean

    source_dir = tmp_path / "source_repo"
    source_dir.mkdir()

    # Create safe source files
    (source_dir / "main.py").write_text("print('JARVIS')", encoding="utf-8")
    (source_dir / "README.md").write_text("# Docs", encoding="utf-8")
    config_dir = source_dir / "config"
    config_dir.mkdir()
    (config_dir / "__init__.py").write_text("", encoding="utf-8")
    (config_dir / "jarvis.ico").write_bytes(b"\x00\x00\x01\x00")
    memory_dir = source_dir / "memory"
    memory_dir.mkdir()
    (memory_dir / "__init__.py").write_text("", encoding="utf-8")

    # Place local sensitive files and noise
    (config_dir / "api_keys.json").write_text('{"key": "LOCAL_ONLY"}', encoding="utf-8")
    (config_dir / "api_keys.json.bak").write_text('{"key": "LOCAL_BAK"}', encoding="utf-8")
    certs_dir = config_dir / "certs"
    certs_dir.mkdir()
    (certs_dir / "jarvis.key").write_text("PRIVATE_KEY_BYTES", encoding="utf-8")
    (memory_dir / "long_term.json").write_text('{"user": "data"}', encoding="utf-8")
    (memory_dir / "briefing_cache.json").write_text('{"weather": {}}', encoding="utf-8")
    logs_dir = source_dir / "logs"
    logs_dir.mkdir()
    (logs_dir / "jarvis.log").write_text("2026-10-18 log line", encoding="utf-8")

    pycache_dir = source_dir / "__pycache__"
    pycache_dir.mkdir()
    (pycache_dir / "main.cpython-314.pyc").write_bytes(b"\x00" * 10)

    output_zip = tmp_path / "dist" / "export.zip"

    success, included = export_clean.create_clean_export(source_dir, output_zip)
    assert success is True
    assert output_zip.is_file()

    # Verify no sensitive path made it into the zip
    with zipfile.ZipFile(output_zip, "r") as zf:
        namelist = zf.namelist()
        for name in namelist:
            assert check_package.check_sensitive_path(name) is None, f"Sensitive file in zip: {name}"

    assert "main.py" in included
    assert "README.md" in included
    assert "config/__init__.py" in included
    assert "config/api_keys.json" not in included
    assert "config/certs/jarvis.key" not in included
    assert "memory/long_term.json" not in included
    assert "memory/briefing_cache.json" not in included
    assert "logs/jarvis.log" not in included


def test_export_clean_fails_when_secret_planted_in_source(tmp_path):
    """
    If a secret is planted in source code, export_clean must fail, report violation,
    and delete the incomplete zip archive without modifying the source.
    """
    import scripts.export_clean as export_clean

    source_dir = tmp_path / "tainted_repo"
    source_dir.mkdir()

    fake_secret = "AIzaSy" + "B" * 33
    (source_dir / "main.py").write_text(f'API_KEY = "{fake_secret}"', encoding="utf-8")

    output_zip = tmp_path / "dist" / "tainted.zip"

    success, included = export_clean.create_clean_export(source_dir, output_zip)
    assert success is False
    assert not output_zip.exists(), "Incomplete zip must be deleted on validation failure!"
    # Ensure source was not deleted or modified
    assert (source_dir / "main.py").is_file()


def test_check_package_cli_does_not_leak_secret_content_in_report(tmp_path):
    """
    CLI scanning a directory or zip with secrets must report violation paths
    without printing any secret values or file content in stdout/stderr.
    """
    import scripts.check_package as check_package

    repo_dir = tmp_path / "leak_check_repo"
    repo_dir.mkdir()

    fake_secret = "AIzaSy" + "C" * 33
    fake_pem = "-----BEGIN RSA PRIVATE KEY-----\nFAKE_KEY_DATA\n-----END RSA PRIVATE KEY-----"

    (repo_dir / "auth.py").write_text(f'SECRET = "{fake_secret}"', encoding="utf-8")
    (repo_dir / "key.pem").write_text(fake_pem, encoding="utf-8")

    res = subprocess.run(
        [sys.executable, str(Path(check_package.__file__).resolve()), str(repo_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    output = res.stdout + res.stderr

    # Path must be reported
    assert "auth.py" in output
    assert "key.pem" in output

    # Secret content must NEVER appear in output
    assert fake_secret not in output
    assert "FAKE_KEY_DATA" not in output


def test_verify_mobile_artifacts_detects_complete_and_missing():
    """verify_mobile_artifacts accurately confirms presence or identifies missing files."""
    import scripts.check_package as check_package

    complete_set = [
        "headless.py",
        "core/headless_ui.py",
        "requirements-mobile.txt",
        "docs/mobile_guide.md",
        "scripts/setup_termux.sh",
        "scripts/start_mobile.sh",
        "main.py",
    ]
    ok, missing = check_package.verify_mobile_artifacts(complete_set)
    assert ok is True
    assert len(missing) == 0

    incomplete_set = ["headless.py", "main.py"]
    ok, missing = check_package.verify_mobile_artifacts(incomplete_set)
    assert ok is False
    assert "core/headless_ui.py" in missing
    assert "scripts/setup_termux.sh" in missing
    assert "docs/mobile_guide.md" in missing


def test_scan_zip_with_verify_mobile_enforces_mobile_components(tmp_path):
    """scan_zip with verify_mobile=True reports violations if any mobile component is omitted."""
    import scripts.check_package as check_package

    zip_file = tmp_path / "mobile_incomplete.zip"
    with zipfile.ZipFile(zip_file, "w") as zf:
        zf.writestr("main.py", "print('hello')")
        zf.writestr("headless.py", "print('headless')")

    # Regular scan passes (no secrets, safe files)
    ok_regular, violations_regular = check_package.scan_zip(zip_file, verify_mobile=False)
    assert ok_regular is True
    assert len(violations_regular) == 0

    # Mobile scan flags missing artifacts
    ok_mobile, violations_mobile = check_package.scan_zip(zip_file, verify_mobile=True)
    assert ok_mobile is False
    assert len(violations_mobile) >= 1
    rules = [v["rule"] for v in violations_mobile]
    assert any("Missing required mobile artifact" in r for r in rules)


def test_shell_scripts_are_scanned_for_secrets(tmp_path):
    """Shell scripts (.sh) in package must be scanned for secrets just like other text files."""
    import scripts.check_package as check_package

    repo_dir = tmp_path / "sh_repo"
    repo_dir.mkdir()
    scripts_dir = repo_dir / "scripts"
    scripts_dir.mkdir()

    fake_secret = "AIzaSy" + "D" * 33
    sh_file = scripts_dir / "setup_termux.sh"
    sh_file.write_text(f"#!/usr/bin/env bash\nKEY='{fake_secret}'\n", encoding="utf-8")

    success, violations = check_package.scan_directory(repo_dir)
    assert success is False
    assert len(violations) >= 1
    v_messages = " ".join(v["message"] for v in violations)
    assert "setup_termux.sh" in v_messages
    assert fake_secret not in v_messages, "Secret must never leak in report!"


def test_export_clean_includes_mobile_and_headless_files(tmp_path):
    """
    create_clean_export includes all mobile artifacts (headless.py, headless_ui.py,
    requirements-mobile.txt, docs/mobile_guide.md, scripts/*.sh) and succeeds.
    """
    import scripts.check_package as check_package
    import scripts.export_clean as export_clean

    source_dir = tmp_path / "mobile_source"
    source_dir.mkdir()

    # Create root files
    (source_dir / "main.py").write_text("print('main')", encoding="utf-8")
    (source_dir / "headless.py").write_text("print('headless')", encoding="utf-8")
    (source_dir / "requirements-mobile.txt").write_text("fastapi\n", encoding="utf-8")

    # Create core/
    core_dir = source_dir / "core"
    core_dir.mkdir()
    (core_dir / "headless_ui.py").write_text("class HeadlessUI: pass\n", encoding="utf-8")

    # Create docs/
    docs_dir = source_dir / "docs"
    docs_dir.mkdir()
    (docs_dir / "mobile_guide.md").write_text("# Mobile Guide\n", encoding="utf-8")

    # Create scripts/
    scripts_dir = source_dir / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "setup_termux.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (scripts_dir / "start_mobile.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")

    output_zip = tmp_path / "dist" / "export_mobile.zip"

    success, included = export_clean.create_clean_export(source_dir, output_zip)
    assert success is True
    assert output_zip.is_file()

    expected_mobile = [
        "headless.py",
        "core/headless_ui.py",
        "requirements-mobile.txt",
        "docs/mobile_guide.md",
        "scripts/setup_termux.sh",
        "scripts/start_mobile.sh",
    ]
    for exp in expected_mobile:
        assert exp in included, f"Expected {exp} in export"

