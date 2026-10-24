"""
scripts/check_package.py — Packaging safety and hygiene scanner for MARK LV.

Scans the repository or export archives (.zip) to ensure no secrets, transient logs,
quarantine files, runtime backups, or active credentials enter distributed packages.
Adheres to .gitignore rules for non-sensitive files and NEVER prints detected secret values.
"""

import argparse
import fnmatch
import os
import re
import sys
import zipfile
from pathlib import Path


# ── Secret Pattern Definitions ───────────────────────────────────────────────

SECRET_PATTERNS = [
    (
        "Google API Key",
        re.compile(r"AIza[0-9A-Za-z\-_]{35}"),
    ),
    (
        "Bearer Token",
        re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]{20,}=*"),
    ),
    (
        "PEM Private Key",
        re.compile(r"-----BEGIN\s+(?:RSA|EC|OPENSSH|DSA|PRIVATE)\s+KEY"),
    ),
    (
        "AWS Access Key ID",
        re.compile(r"AKIA[0-9A-Z]{16}"),
    ),
]

# Sensitive / prohibited directory components
SENSITIVE_DIR_NAMES = {
    "certs",
    "whatsapp_web",
    "logs",
    "quarantine",
    "backup",
    "backups",
}

# Required mobile and headless components for clean distribution packages
REQUIRED_MOBILE_ARTIFACTS = [
    "headless.py",
    "core/headless_ui.py",
    "requirements-mobile.txt",
    "docs/mobile_guide.md",
    "scripts/setup_termux.sh",
    "scripts/start_mobile.sh",
]

BANNED_DIR_PARTS = [
    "quarantine",
    "logs",
    "certs",
    "whatsapp_web",
    "backup",
    "backups",
]

# Sensitive file glob patterns (checked against file name)
SENSITIVE_FILE_PATTERNS = [
    "api_keys*.json*",
    "*.key",
    "*.pem",
    "long_term.json*",
    "*.log",
    "*.log.*",
    "token*.json*",
    "client_secret*.json*",
    ".env*",
    "*credentials*.json*",
    "plugin_trust.json",
    "*plugin_trust*.json*",
    "briefing_cache*.json*",
    "*cache*.json*",
    "*.bak*",
]

# Files and directory stems banned from release packaging
BANNED_FILE_SUBSTRINGS = [
    "api_keys.json",
    "plugin_trust.json",
    "long_term.json",
    "briefing_cache.json",
]

BANNED_EXTENSIONS = [
    ".enc",
    ".bak",
]

# Directories unconditionally skipped during package scanning
ALWAYS_IGNORE_DIRS = {
    ".git",
    ".github",
    ".pytest_cache",
    "__pycache__",
    ".venv",
    "venv",
    "build",
    "dist",
    ".idea",
    ".vscode",
    "tests",
}

# Binary and non-text extensions to skip content regex scanning
BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".ico", ".gif", ".webp",
    ".mp3", ".wav", ".ogg", ".pcm",
    ".pyc", ".pyo", ".pyd",
    ".exe", ".dll", ".so", ".dylib",
    ".zip", ".tar", ".gz", ".7z",
    ".pdf", ".docx", ".pptx", ".xlsx",
    ".obj",
}


def load_gitignore_rules(root_dir: Path) -> list[str]:
    """Parse .gitignore if present in root_dir, normalizing patterns."""
    gitignore_path = root_dir / ".gitignore"
    rules = []
    if gitignore_path.is_file():
        try:
            for line in gitignore_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    rules.append(stripped)
        except Exception:
            pass
    return rules


def is_path_ignored(rel_path_str: str, gitignore_rules: list[str]) -> bool:
    """Check if rel_path_str matches ALWAYS_IGNORE_DIRS or any .gitignore rule."""
    parts = Path(rel_path_str).parts
    if any(p in ALWAYS_IGNORE_DIRS for p in parts):
        return True

    # Normalize to forward slashes for gitignore fnmatch
    norm_path = rel_path_str.replace("\\", "/")
    norm_name = Path(norm_path).name

    for pattern in gitignore_rules:
        pat = pattern.replace("\\", "/")
        # Directory pattern (ends with /)
        if pat.endswith("/"):
            dir_pat = pat.rstrip("/")
            if any(fnmatch.fnmatch(p, dir_pat) for p in parts[:-1]):
                return True
            if fnmatch.fnmatch(norm_path, f"*{dir_pat}*"):
                return True
        else:
            if fnmatch.fnmatch(norm_path, pat) or fnmatch.fnmatch(norm_name, pat):
                return True
            if fnmatch.fnmatch(norm_path, f"*/{pat}"):
                return True

    return False


def check_sensitive_path(rel_path_str: str) -> str | None:
    """
    Check if a relative path matches any sensitive/banned file pattern or directory.
    Returns the rule name if sensitive, or None if safe.
    NEVER leaks or inspects content here.
    """
    norm = rel_path_str.replace("\\", "/").strip("/")
    parts = norm.split("/") if norm else []
    if not parts:
        return None

    fname = parts[-1].lower()
    parts_lower = [p.lower() for p in parts]

    # Permit explicit template / example files
    if "example" in fname or "template" in fname:
        return None

    # 1. Directory checks
    for bdir in SENSITIVE_DIR_NAMES:
        if bdir in parts_lower:
            return f"Banned directory '{bdir}'"

    # 2. File pattern checks
    for pat in SENSITIVE_FILE_PATTERNS:
        if fnmatch.fnmatch(fname, pat):
            return f"Banned file pattern '{pat}'"

    # 3. Substrings & extensions
    for bsub in BANNED_FILE_SUBSTRINGS:
        if bsub in fname:
            return f"Banned file substring '{bsub}'"

    for bext in BANNED_EXTENSIONS:
        if fname.endswith(bext) or f"{bext}." in fname:
            return f"Banned extension '{bext}'"

    return None


def scan_content_for_secrets(content: str, rel_path_str: str) -> list[dict]:
    """Scan text content for secret patterns without exposing secret values."""
    violations = []
    for rule_name, regex in SECRET_PATTERNS:
        match = regex.search(content)
        if match:
            # Report violation WITHOUT printing the matched secret text
            violations.append({
                "path": rel_path_str,
                "rule": rule_name,
                "message": f"Found forbidden secret pattern '{rule_name}' in {rel_path_str}",
            })
    return violations


def scan_file_for_secrets(file_path: Path, rel_path_str: str) -> list[dict]:
    """Scan file on disk for secret patterns without exposing secret values."""
    if file_path.suffix.lower() in BINARY_EXTENSIONS:
        return []

    try:
        content = file_path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        return [{"path": rel_path_str, "rule": "Unreadable file", "message": f"Error reading file: {e}"}]

    return scan_content_for_secrets(content, rel_path_str)


def verify_mobile_artifacts(target) -> tuple[bool, list[str]]:
    """
    Verify that all required mobile / headless support artifacts are present
    in target (which may be a zip path, directory Path, or collection of relative path strings).
    Returns (success_bool, missing_list).
    """
    if isinstance(target, (str, Path)):
        p = Path(target).resolve()
        if p.is_file() and (p.suffix.lower() == ".zip" or zipfile.is_zipfile(p)):
            with zipfile.ZipFile(p, "r") as zf:
                paths = {info.filename.replace("\\", "/") for info in zf.infolist()}
        elif p.is_dir():
            paths = set()
            for root, _, files in os.walk(p):
                for f in files:
                    rel = os.path.relpath(os.path.join(root, f), p).replace("\\", "/")
                    paths.add(rel)
        else:
            return False, list(REQUIRED_MOBILE_ARTIFACTS)
    elif isinstance(target, (list, set, tuple)):
        paths = {str(item).replace("\\", "/") for item in target}
    else:
        return False, list(REQUIRED_MOBILE_ARTIFACTS)

    missing = [req for req in REQUIRED_MOBILE_ARTIFACTS if req not in paths]
    return (len(missing) == 0), missing


def scan_zip(zip_path: Path | str, verify_mobile: bool = False) -> tuple[bool, list[dict]]:
    """
    Scan a .zip archive for banned packaging artifacts and secret patterns.
    If verify_mobile is True, also verifies that required mobile artifacts are present.
    Returns (success_bool, list_of_violations).
    """
    z_path = Path(zip_path).resolve()
    violations = []

    if not z_path.is_file():
        return False, [{"path": str(z_path), "rule": "Missing archive", "message": f"Zip file not found: {z_path}"}]

    if verify_mobile:
        mob_ok, missing_mob = verify_mobile_artifacts(z_path)
        if not mob_ok:
            for m in missing_mob:
                violations.append({
                    "path": m,
                    "rule": "Missing required mobile artifact",
                    "message": f"Clean distribution archive missing required mobile component: {m}",
                })

    try:
        with zipfile.ZipFile(z_path, "r") as zf:
            for info in zf.infolist():
                entry_name = info.filename.replace("\\", "/")

                # Check sensitive path
                sens_rule = check_sensitive_path(entry_name)
                if sens_rule:
                    violations.append({
                        "path": entry_name,
                        "rule": sens_rule,
                        "message": f"Prohibited sensitive artifact found in archive: {entry_name}",
                    })
                    continue

                # Skip directory entries
                if entry_name.endswith("/"):
                    continue

                # Check ALWAYS_IGNORE_DIRS (e.g. tests/)
                parts = Path(entry_name).parts
                if any(p in ALWAYS_IGNORE_DIRS for p in parts):
                    continue

                # Skip binary extensions
                suffix = Path(entry_name).suffix.lower()
                if suffix in BINARY_EXTENSIONS:
                    continue

                # Scan file content for secrets
                try:
                    raw = zf.read(info)
                    text = raw.decode("utf-8", errors="ignore")
                    violations.extend(scan_content_for_secrets(text, entry_name))
                except Exception as e:
                    violations.append({
                        "path": entry_name,
                        "rule": "Unreadable zip entry",
                        "message": f"Error reading zip entry {entry_name}: {e}",
                    })
    except Exception as e:
        return False, [{"path": str(z_path), "rule": "Corrupt archive", "message": f"Error reading zip archive: {e}"}]

    success = (len(violations) == 0)
    return success, violations


def scan_directory(root_dir: Path | str) -> tuple[bool, list[dict]]:
    """
    Scan root_dir for banned packaging artifacts and secret patterns.
    Returns (success_bool, list_of_violations).
    """
    root = Path(root_dir).resolve()
    gitignore_rules = load_gitignore_rules(root)
    violations = []

    for current_dir, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(current_dir, root)
        if rel_dir == ".":
            rel_dir = ""

        # Filter directories to descend into
        filtered_dirnames = []
        for d in dirnames:
            rel_d = os.path.normpath(os.path.join(rel_dir, d)).replace("\\", "/")
            parts_d = Path(rel_d).parts

            if any(p in ALWAYS_IGNORE_DIRS for p in parts_d):
                continue

            # Check if directory itself is sensitive
            dir_sens_rule = check_sensitive_path(rel_d)
            if dir_sens_rule:
                # Sensitive directory: keep it to check files inside, but also check if empty
                sub_entries = os.listdir(Path(current_dir) / d)
                if not sub_entries:
                    violations.append({
                        "path": rel_d + "/",
                        "rule": dir_sens_rule,
                        "message": f"Prohibited empty sensitive directory in package: {rel_d}/",
                    })
            elif is_path_ignored(rel_d, gitignore_rules):
                continue

            filtered_dirnames.append(d)

        dirnames[:] = filtered_dirnames

        for fname in filenames:
            rel_path = os.path.normpath(os.path.join(rel_dir, fname))
            rel_path_str = str(rel_path).replace("\\", "/")

            # 1. Check if path is sensitive (NEVER bypassed by gitignore)
            sens_rule = check_sensitive_path(rel_path_str)
            if sens_rule:
                violations.append({
                    "path": rel_path_str,
                    "rule": sens_rule,
                    "message": f"Prohibited sensitive artifact in package: {rel_path_str}",
                })
                continue

            # 2. Check gitignore (only for non-sensitive paths)
            if is_path_ignored(rel_path_str, gitignore_rules):
                continue

            # 3. Check file content for secrets
            file_path = Path(current_dir) / fname
            file_violations = scan_file_for_secrets(file_path, rel_path_str)
            violations.extend(file_violations)

    success = (len(violations) == 0)
    return success, violations


def scan_target(target: Path | str, verify_mobile: bool = False) -> tuple[bool, list[dict]]:
    """Scan either a directory or a .zip archive."""
    p = Path(target).resolve()
    if p.is_file() and (p.suffix.lower() == ".zip" or zipfile.is_zipfile(p)):
        return scan_zip(p, verify_mobile=verify_mobile)
    elif p.is_dir():
        success, violations = scan_directory(p)
        if verify_mobile:
            mob_ok, missing_mob = verify_mobile_artifacts(p)
            if not mob_ok:
                for m in missing_mob:
                    violations.append({
                        "path": m,
                        "rule": "Missing required mobile artifact",
                        "message": f"Target missing required mobile component: {m}",
                    })
                success = False
        return success, violations
    else:
        return False, [{"path": str(target), "rule": "Invalid target", "message": f"Target is neither a directory nor a zip file: {target}"}]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Packaging safety and hygiene scanner for MARK LV.")
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Path to target directory or zip archive (default: current working directory)",
    )
    parser.add_argument(
        "--verify-mobile",
        action="store_true",
        help="Also verify that all required mobile components are present",
    )

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    target_path = Path(args.target) if args.target else Path.cwd()

    print(f"[PackageCheck] Scanning target: {target_path}")
    if args.verify_mobile:
        print("[PackageCheck] Verifying required mobile distribution components...")
    success, violations = scan_target(target_path, verify_mobile=args.verify_mobile)

    if not success:
        print(f"\n[PackageCheck] [FAIL] Found {len(violations)} packaging violation(s):")
        for v in violations:
            print(f"  - [{v['rule']}] Path: {v['path']}")
        print("\nEnsure all credentials, logs, backups, and quarantine files are gitignored or removed.")
        return 1

    print("[PackageCheck] [OK] No unignored secrets or prohibited artifacts found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
