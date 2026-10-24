"""
scripts/export_clean.py — Clean exporter for MARK LV.

Generates a clean distribution archive (.zip) containing only safe project source
and configuration templates. Automatically excludes secrets, personal memory,
runtime logs, backups, and build/environment artifacts.
Validates the generated archive using check_package.py before completion.
If validation fails, the incomplete archive is immediately deleted and exits with error.
Never modifies source files. Uses standard library only.
"""

import argparse
import fnmatch
import os
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

# Add project root to sys.path to allow importing check_package
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.check_package import check_sensitive_path, scan_zip, verify_mobile_artifacts, REQUIRED_MOBILE_ARTIFACTS


# Directories excluded from clean packaging
EXCLUDED_DIRS = {
    ".git",
    ".github",
    ".pytest_cache",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    "ENV",
    ".clean-venv",
    "build",
    "dist",
    ".idea",
    ".vscode",
    "certs",
    "whatsapp_web",
    "logs",
    "quarantine",
    "backup",
    "backups",
}

# File patterns excluded from clean packaging
EXCLUDED_FILE_PATTERNS = [
    "*.py[cod]",
    "*$py.class",
    "*.so",
    "*.dll",
    "*.dylib",
    "*.swp",
    "*~",
    "*.tmp",
    "*.bak*",
    "*.enc*",
    "*cache*.json",
    "*briefing_cache*",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    "*.zip",
    "*.tar",
    "*.gz",
    "*.7z",
]


def is_file_excluded(rel_path_str: str) -> bool:
    """Check if file matches any exclusion rule (sensitive or transient/build)."""
    norm = rel_path_str.replace("\\", "/").strip("/")
    parts = norm.split("/") if norm else []
    if not parts:
        return True

    # 1. Directory exclusion
    if any(p.lower() in EXCLUDED_DIRS for p in parts[:-1]):
        return True

    # 2. Check check_package's sensitive definitions
    if check_sensitive_path(norm) is not None:
        return True

    # 3. Transient / build artifact patterns
    fname = parts[-1].lower()
    for pat in EXCLUDED_FILE_PATTERNS:
        if fnmatch.fnmatch(fname, pat):
            return True

    return False


def collect_export_files(source_dir: Path) -> list[tuple[Path, str]]:
    """
    Collect all files eligible for export.
    Returns list of (absolute_file_path, relative_path_str).
    Never modifies source files.
    """
    files_to_export = []
    source = source_dir.resolve()

    for current_dir, dirnames, filenames in os.walk(source):
        rel_dir = os.path.relpath(current_dir, source)
        if rel_dir == ".":
            rel_dir = ""

        # Prune excluded directories in-place
        pruned = []
        for d in dirnames:
            rel_d = os.path.normpath(os.path.join(rel_dir, d)).replace("\\", "/")
            parts_d = [p.lower() for p in Path(rel_d).parts]
            if any(p in EXCLUDED_DIRS for p in parts_d):
                continue
            if check_sensitive_path(rel_d) is not None:
                continue
            pruned.append(d)
        dirnames[:] = pruned

        for fname in filenames:
            rel_path = os.path.normpath(os.path.join(rel_dir, fname))
            rel_path_str = str(rel_path).replace("\\", "/")

            if is_file_excluded(rel_path_str):
                continue

            full_path = Path(current_dir) / fname
            files_to_export.append((full_path, rel_path_str))

    return files_to_export


def create_clean_export(source_dir: Path, output_zip: Path, verify_mobile: bool | None = None) -> tuple[bool, list[str]]:
    """
    Create a clean zip archive from source_dir into output_zip.
    Validates output archive with scan_zip.
    If verify_mobile is True (or auto-detected when headless.py exists in source_dir),
    verifies that all essential mobile components are present.
    Deletes output_zip if validation fails.
    Returns (success_bool, list_of_included_relative_paths).
    """
    source = source_dir.resolve()
    out_zip = output_zip.resolve()

    if verify_mobile is None:
        verify_mobile = (source / "headless.py").exists()

    out_zip.parent.mkdir(parents=True, exist_ok=True)

    export_files = collect_export_files(source)
    included_rel_paths = []

    # Write clean zip
    try:
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for full_path, rel_path_str in export_files:
                zf.write(full_path, arcname=rel_path_str)
                included_rel_paths.append(rel_path_str)
    except Exception as e:
        if out_zip.exists():
            out_zip.unlink()
        print(f"[ExportClean] [ERROR] Failed to write zip archive: {e}", file=sys.stderr)
        return False, []

    # Verify presence of essential mobile artifacts if enabled
    if verify_mobile:
        mobile_ok, missing_mobile = verify_mobile_artifacts(included_rel_paths)
        if not mobile_ok:
            print(f"[ExportClean] [FAIL] Clean export missing required mobile components: {missing_mobile}", file=sys.stderr)
            if out_zip.exists():
                out_zip.unlink()
            return False, []

    # Validate generated zip with check_package scanner
    print(f"[ExportClean] Verifying generated archive with package safety scanner...")
    valid, violations = scan_zip(out_zip, verify_mobile=verify_mobile)

    if not valid:
        print(f"[ExportClean] [FAIL] Verification failed! Deleting corrupt/insecure zip archive.", file=sys.stderr)
        for v in violations:
            print(f"  - [{v['rule']}] Path: {v['path']}", file=sys.stderr)
        if out_zip.exists():
            out_zip.unlink()
        return False, []

    print(f"[ExportClean] [OK] Archive verified cleanly. No sensitive or prohibited paths detected.")
    return True, included_rel_paths


def print_export_summary(output_zip: Path, included_paths: list[str]) -> None:
    """Print structured summary of files included in the clean archive by folder."""
    grouped = defaultdict(list)
    for p in included_paths:
        parts = p.split("/")
        if len(parts) == 1:
            folder = "(root)"
            name = parts[0]
        else:
            folder = parts[0] + "/"
            name = "/".join(parts[1:])
        grouped[folder].append(name)

    print("\n" + "=" * 60)
    print("  MARK LV -- Clean Export Summary")
    print(f"  Archive: {output_zip}")
    print(f"  Total files: {len(included_paths)}")
    print("=" * 60)

    for folder in sorted(grouped.keys()):
        files = grouped[folder]
        print(f"\n[{folder}] ({len(files)} files):")
        for f in sorted(files):
            print(f"   * {f}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a clean distribution export of MARK LV.")
    parser.add_argument(
        "--source",
        type=Path,
        default=ROOT_DIR,
        help="Source directory of the project (default: project root)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT_DIR / "dist" / "MARK-LV-clean.zip",
        help="Target zip file path (default: dist/MARK-LV-clean.zip)",
    )

    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    source_dir = args.source.resolve()
    output_zip = args.output.resolve()

    print(f"[ExportClean] Source directory: {source_dir}")
    print(f"[ExportClean] Target archive:   {output_zip}")

    success, included_paths = create_clean_export(source_dir, output_zip)

    if not success:
        return 1

    print_export_summary(output_zip, included_paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
