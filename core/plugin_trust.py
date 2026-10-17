"""
core/plugin_trust.py — SHA-256 cryptographic trust and approval gate for plugins.

Guarantees:
- Plugins must have their SHA-256 recorded in config/plugin_trust.json before execution.
- Unregistered plugins trigger a confirm.request gate for initial approval.
- Any modification to a plugin file on disk alters its SHA-256 and requires a NEW confirmation.
- Trust records are persisted safely using safe_io.save_atomic.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Optional, Callable

from core import safe_io
from core import confirm
from core.logger import get_logger
from memory import config_manager

_log = get_logger("plugin_trust")

TRUST_FILE: Path = config_manager.CONFIG_DIR / "plugin_trust.json"
CURRENT_TRUST_SCHEMA: int = 1


def compute_hash(file_path: Path | str) -> str:
    """Compute SHA-256 hex digest of a file."""
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Plugin file not found: {p}")
    hasher = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def _load_trust_store() -> dict:
    """Load trust records from TRUST_FILE safely."""
    if not TRUST_FILE.exists():
        return {"schema_version": CURRENT_TRUST_SCHEMA, "trusted_hashes": {}}
    try:
        data = safe_io.load_json_safe(TRUST_FILE, max_bytes=2_000_000, allowed_types=(dict,))
        if not isinstance(data.get("trusted_hashes"), dict):
            data["trusted_hashes"] = {}
        return data
    except Exception as e:
        _log.warning(f"Error loading plugin trust store ({e}), resetting to empty.", exc_info=True)
        return {"schema_version": CURRENT_TRUST_SCHEMA, "trusted_hashes": {}}


def _save_trust_store(store: dict) -> None:
    """Save trust store atomically."""
    store["schema_version"] = CURRENT_TRUST_SCHEMA
    safe_io.save_atomic(TRUST_FILE, store, keep_backup=True)


def get_trusted_hash(plugin_name: str) -> Optional[str]:
    """Retrieve recorded SHA-256 hash for a given plugin name, if trusted."""
    store = _load_trust_store()
    rec = store.get("trusted_hashes", {}).get(plugin_name)
    if isinstance(rec, dict):
        return rec.get("sha256")
    elif isinstance(rec, str):
        return rec
    return None


def trust_plugin(plugin_name: str, file_path: Path | str) -> str:
    """Record or update trusted SHA-256 hash for a plugin file."""
    p = Path(file_path)
    sha256 = compute_hash(p)
    store = _load_trust_store()
    store.setdefault("trusted_hashes", {})[plugin_name] = {
        "file": p.name,
        "sha256": sha256,
        "approved_at": datetime.now().isoformat(),
    }
    _save_trust_store(store)
    _log.info(f"Plugin '{plugin_name}' ({p.name}) trusted with SHA-256: {sha256[:12]}...")
    return sha256


def verify_plugin_trust(plugin_name: str, file_path: Path | str) -> tuple[bool, str, Optional[str]]:
    """
    Check if plugin matches trusted SHA-256.
    Returns:
      (is_trusted, current_sha256, trusted_sha256)
    """
    current_sha256 = compute_hash(file_path)
    trusted_sha256 = get_trusted_hash(plugin_name)
    if not trusted_sha256:
        return False, current_sha256, None
    return (current_sha256 == trusted_sha256), current_sha256, trusted_sha256


def request_trust_confirmation(
    plugin_name: str,
    file_path: Path | str,
    on_approved: Callable[[], str],
) -> str:
    """
    Issue a confirm.request on the HUD for unapproved or modified plugin code.
    """
    p = Path(file_path)
    current_sha = compute_hash(p)
    trusted_sha = get_trusted_hash(plugin_name)

    is_modified = trusted_sha is not None and trusted_sha != current_sha

    if is_modified:
        title = f"PLUGIN MODIFIED: {plugin_name}"
        detail = (
            f"Plugin file '{p.name}' has been modified on disk since last approval!\n"
            f"Previous hash: {trusted_sha[:12]}…\n"
            f"New hash:      {current_sha[:12]}…\n"
            f"Authorize running the updated code?"
        )
        key = f"plugin_trust_modified_{plugin_name}"
    else:
        title = f"ALLOW PLUGIN: {plugin_name}"
        detail = (
            f"Untrusted plugin '{plugin_name}' ({p.name}) requested execution.\n"
            f"SHA-256: {current_sha[:16]}…\n"
            f"Authorize running this plugin in the sandbox?"
        )
        key = f"plugin_trust_new_{plugin_name}"

    def _on_confirm() -> str:
        trust_plugin(plugin_name, p)
        return on_approved()

    return confirm.request(
        key=key,
        title=title,
        detail=detail,
        run=_on_confirm,
    )
