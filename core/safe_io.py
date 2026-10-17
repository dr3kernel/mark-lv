"""
core/safe_io.py — Safe, atomic persistence, robust JSON loading, and quarantine.

Guarantees:
- Atomic saves via same-directory temp files, flush, fsync, and os.replace.
- Automatic .bak preservation before replacing existing files.
- Safe JSON loading: pre-read file size check, binary/null byte check,
  rejection of NaN/Infinity, duplicate key enforcement, and recursion depth caps.
- Quarantine: moving corrupt/unreadable files to <root>/quarantine/ with timestamps;
  never silently deleting them.
- Path validation: traversal protection, symlink escape checks, and Windows reserved
  device names rejection.
"""

from __future__ import annotations

import os
import sys
import json
import time
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Tuple, Type


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
QUARANTINE_DIR = BASE_DIR / "quarantine"

_RESERVED_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def validate_path(path: Path | str, base_dir: Optional[Path | str] = None) -> Path:
    """
    Validate path against path traversal, symlink escapes, and Windows reserved names.
    """
    p = Path(path)
    
    # Check all parts and stem for Windows reserved device names
    for part in p.parts:
        stem = Path(part).stem.upper()
        if stem in _RESERVED_DEVICE_NAMES:
            raise ValueError(f"Path '{p}' uses a Windows reserved device name: '{stem}'.")

    if base_dir is not None:
        resolved_base = Path(base_dir).resolve()
        resolved_p = p.resolve()
        try:
            resolved_p.relative_to(resolved_base)
        except ValueError:
            raise ValueError(
                f"Path '{p}' escapes base directory '{base_dir}' (traversal disallowed)."
            )
        
        # Check if any parent or the path itself is a symlink pointing outside base_dir
        curr = p
        while curr != curr.parent:
            if curr.is_symlink():
                target = curr.resolve()
                try:
                    target.relative_to(resolved_base)
                except ValueError:
                    raise ValueError(f"Symlink '{curr}' points outside base directory.")
            curr = curr.parent

        return resolved_p

    return p.resolve()


def save_atomic(
    target_path: Path | str,
    content: Any,
    keep_backup: bool = True,
    indent: Optional[int] = 2,
) -> Path:
    """
    Atomically save content to target_path using a temporary file in the same directory,
    fsync, and os.replace. Preserves one .bak file if keep_backup=True and target exists.
    """
    target = Path(target_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    if isinstance(content, (dict, list)):
        text = json.dumps(content, ensure_ascii=False, indent=indent, allow_nan=False)
    elif isinstance(content, str):
        text = content
    else:
        raise TypeError(f"Content must be str, dict, or list, got {type(content)}.")

    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")

    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())

        if keep_backup and target.exists():
            bak_path = target.with_suffix(target.suffix + ".bak")
            shutil.copy2(target, bak_path)

        os.replace(tmp_path, target)
        return target
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def load_json_safe(
    path: Path | str,
    max_bytes: int = 1_000_000,
    max_depth: int = 20,
    allowed_types: Tuple[Type, ...] = (dict,),
) -> Any:
    """
    Safely read and parse a JSON file with pre-read size checking, binary byte check,
    disallowed constants (NaN/Infinity), duplicate key detection, and recursion depth limits.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")

    size = p.stat().st_size
    if size == 0:
        raise ValueError(f"File '{p.name}' is empty (0 bytes).")
    if size > max_bytes:
        raise ValueError(
            f"File '{p.name}' size ({size} bytes) exceeds maximum limit ({max_bytes} bytes)."
        )

    raw_bytes = p.read_bytes()
    if b"\x00" in raw_bytes:
        raise ValueError(f"Binary/null bytes detected in JSON file '{p.name}'.")

    text = raw_bytes.decode("utf-8")

    def _reject_constant(val: str) -> None:
        raise ValueError(f"Disallowed constant '{val}' in JSON (NaN/Infinity disallowed).")

    def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        seen = set()
        res = {}
        for k, v in pairs:
            if k in seen:
                raise ValueError(f"Duplicate key '{k}' in JSON object.")
            seen.add(k)
            res[k] = v
        return res

    try:
        data = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicates,
        )
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON syntax in '{p.name}': {e}") from e

    def _check_depth(val: Any, depth: int = 1) -> None:
        if depth > max_depth:
            raise ValueError(
                f"JSON nesting depth exceeds maximum limit of {max_depth} in '{p.name}'."
            )
        if isinstance(val, dict):
            for child in val.values():
                _check_depth(child, depth + 1)
        elif isinstance(val, list):
            for child in val:
                _check_depth(child, depth + 1)

    _check_depth(data)

    if not isinstance(data, allowed_types):
        raise TypeError(
            f"Root JSON object in '{p.name}' must be one of {allowed_types}, got {type(data)}."
        )

    return data


def quarantine(
    corrupt_path: Path | str,
    quarantine_dir: Optional[Path | str] = None,
    reason: str = "",
) -> Path:
    """
    Move a corrupt or invalid file to the quarantine directory with a timestamp.
    Never deletes the original data.
    """
    src = Path(corrupt_path)
    if not src.exists():
        raise FileNotFoundError(f"Cannot quarantine non-existent file: {src}")

    q_dir = Path(quarantine_dir) if quarantine_dir is not None else QUARANTINE_DIR
    q_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = q_dir / f"{src.stem}_{timestamp}{src.suffix}"

    shutil.move(str(src), str(dest))

    if reason:
        reason_file = q_dir / f"{dest.name}.reason.txt"
        try:
            reason_file.write_text(reason, encoding="utf-8")
        except Exception:
            pass

    return dest
