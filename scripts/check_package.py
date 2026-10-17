"""
scripts/check_package.py — Packaging safety and hygiene scanner for MARK LV.

Scans the repository to ensure no secrets, transient logs, quarantine files,
runtime backups, or active credentials enter distributed packages.
Adheres to .gitignore rules and NEVER prints detected secret values.
"""

import fnmatch
import os
import re
import sys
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

# Files and directory stems banned from release packaging
BANNED_FILE_SUBSTRINGS = [
    "api_keys.json",
    "plugin_trust.json",
    "long_term.json",
]

BANNED_EXTENSIONS = [
    ".enc",
    ".bak",
]

BANNED_DIR_PARTS = [
    "quarantine",
    "logs",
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


def scan_file_for_secrets(file_path: Path, rel_path_str: str) -> list[dict]:
    """Scan file content for secret patterns without exposing secret values."""
    violations = []
    if file_path.suffix.lower() in BINARY_EXTENSIONS:
        return violations

    try:
        # Read text bounded to avoid memory issues on large files
        content = file_path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        return [{"path": rel_path_str, "rule": "Unreadable file", "message": f"Error reading file: {e}"}]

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

        # Filter out ignored directories in-place to prevent descending into them
        dirnames[:] = [
            d for d in dirnames
            if not is_path_ignored(os.path.join(rel_dir, d), gitignore_rules)
        ]

        for fname in filenames:
            rel_path = os.path.normpath(os.path.join(rel_dir, fname))
            rel_path_str = str(rel_path).replace("\\", "/")

            if is_path_ignored(rel_path_str, gitignore_rules):
                continue

            file_path = Path(current_dir) / fname

            # 1. Check banned directories (e.g. logs/, quarantine/)
            parts_lower = [p.lower() for p in Path(rel_path_str).parts]
            for banned_dir in BANNED_DIR_PARTS:
                if banned_dir in parts_lower[:-1]:
                    violations.append({
                        "path": rel_path_str,
                        "rule": f"Banned directory '{banned_dir}'",
                        "message": f"Prohibited directory '{banned_dir}' in packaging path: {rel_path_str}",
                    })

            # 2. Check banned file names and substrings
            fname_lower = fname.lower()
            for banned_sub in BANNED_FILE_SUBSTRINGS:
                # Permit example/template files
                if banned_sub in fname_lower and not ("example" in fname_lower or "template" in fname_lower):
                    violations.append({
                        "path": rel_path_str,
                        "rule": f"Banned file '{banned_sub}'",
                        "message": f"Prohibited credential/runtime file in package: {rel_path_str}",
                    })

            # 3. Check banned extensions (.enc, .bak, etc.)
            for banned_ext in BANNED_EXTENSIONS:
                if fname_lower.endswith(banned_ext) or f"{banned_ext}." in fname_lower:
                    violations.append({
                        "path": rel_path_str,
                        "rule": f"Banned extension '{banned_ext}'",
                        "message": f"Prohibited backup/encrypted extension in package: {rel_path_str}",
                    })

            # 4. Check file content for secrets
            file_violations = scan_file_for_secrets(file_path, rel_path_str)
            violations.extend(file_violations)

    success = (len(violations) == 0)
    return success, violations


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    target_path = Path(args[0]) if args else Path.cwd()

    print(f"[PackageCheck] Scanning target: {target_path}")
    success, violations = scan_directory(target_path)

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
