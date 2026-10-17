import json
import re
from datetime import datetime
from threading import RLock
from pathlib import Path
import sys

from typing import Callable, Optional

from core import safe_io
from core import prompt_safety
from core import crypto_store
from core.logger import get_logger

_log = get_logger("memory")
_password_provider: Optional[Callable[[], Optional[str]]] = None


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR               = get_base_dir()
MEMORY_PATH            = BASE_DIR / "memory" / "long_term.json"
_lock                  = RLock()
MAX_VALUE_LENGTH       = 380
CURRENT_SCHEMA_VERSION = 1

_degraded_mode: bool   = False
_degraded_reason: str  = ""
_encryption_active: bool = False


def is_degraded_mode() -> bool:
    return _degraded_mode


def get_degraded_reason() -> str:
    return _degraded_reason

# ── Why there are two very different numbers here ────────────────────────────
#
# There used to be one: MEMORY_MAX_CHARS = 2200, applied to the whole store. It
# was a *storage* limit, and it existed only because the entire memory was
# pasted into the system prompt on every connect — so growing the memory grew
# every single request. When it filled, _trim_to_limit() deleted the oldest
# entries and printed one line to a console nobody reads. A memory described as
# "deeply remembers projects, preferences and personal context" was in practice
# two pages long, and quietly forgot your sister's name after a few weeks.
#
# Storage and prompt budget are now separate concerns:
#
#   MEMORY_MAX_CHARS  — a runaway guard, not a feature limit. Nothing normal
#                       reaches it; a bug writing in a loop does.
#   PROMPT_CORE_CHARS — what actually rides in the system prompt every session.
#                       Smaller than the old whole-memory dump, so sessions
#                       start *faster* than before, not slower.
#
# Everything above the core stays on disk and is fetched on demand by the
# recall_memory tool — see search_memory() and format_memory_for_prompt().
MEMORY_MAX_CHARS  = 200_000
PROMPT_CORE_CHARS = 900
PROMPT_INDEX_CHARS = 420
# Most entries any one category may contribute to the core block, so a person
# with forty stored preferences still gets their sister into the prompt.
PROMPT_MAX_PER_CATEGORY = 6

def _empty_memory() -> dict:
    return {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "identity":      {},
        "preferences":   {},
        "projects":      {},
        "relationships": {},
        "wishes":        {},
        "notes":         {},
    }


def _normalize_and_migrate(data: dict) -> dict:
    base = _empty_memory()
    for key in base:
        if key not in data:
            data[key] = base[key]
    data["schema_version"] = CURRENT_SCHEMA_VERSION
    return data


def load_memory() -> dict:
    global _degraded_mode, _degraded_reason, _encryption_active
    if not MEMORY_PATH.exists():
        return _empty_memory()
    with _lock:
        # 1. Handle encrypted memory file
        if crypto_store.is_encrypted_memory(MEMORY_PATH):
            pwd = crypto_store.get_session_master_password()
            if not pwd and _password_provider:
                try:
                    pwd = _password_provider()
                    if pwd:
                        crypto_store.set_session_master_password(pwd)
                except Exception as p_err:
                    _log.error(f"Error querying password provider: {p_err}", exc_info=True)

            if not pwd:
                _degraded_mode = True
                _degraded_reason = "Encrypted memory locked: master password required. Disk writes blocked."
                _log.warning(f"ENTERED DEGRADED MODE: {_degraded_reason}")
                if _trim_notifier:
                    try:
                        _trim_notifier("SYS: Encrypted memory locked (master password required). Running in DEGRADED MODE (disk writes blocked).")
                    except Exception:
                        pass
                return _empty_memory()

            try:
                raw_bytes = MEMORY_PATH.read_bytes()
                data = crypto_store.decrypt_memory(raw_bytes, pwd)
                _degraded_mode = False
                _degraded_reason = ""
                _encryption_active = True
                return _normalize_and_migrate(data)
            except Exception as e:
                _log.error(f"Failed to decrypt primary memory: {e}", exc_info=True)

                # Check fallback to backup (.bak)
                bak_path = MEMORY_PATH.with_suffix(MEMORY_PATH.suffix + ".bak")
                if bak_path.exists():
                    try:
                        bak_bytes = bak_path.read_bytes()
                        if crypto_store.is_encrypted_memory(bak_bytes):
                            bak_data = crypto_store.decrypt_memory(bak_bytes, pwd)
                        else:
                            bak_data = safe_io.load_json_safe(
                                bak_path,
                                max_bytes=5_000_000,
                                max_depth=15,
                                allowed_types=(dict,),
                            )
                        if isinstance(bak_data, dict):
                            _log.info("Restored memory from backup (.bak).")
                            if _trim_notifier:
                                try:
                                    _trim_notifier("SYS: Primary memory decryption failed; restored from backup (.bak).")
                                except Exception:
                                    pass
                            _degraded_mode = False
                            _degraded_reason = ""
                            return _normalize_and_migrate(bak_data)
                    except Exception as bak_err:
                        _log.error(f"Backup decryption also failed: {bak_err}", exc_info=True)

                q_dest = None
                # Quarantine if data is corrupted or tampered (tag mismatch, truncated, bad magic)
                err_str = str(e).lower()
                if "tag mismatch" in err_str or "tamper" in err_str or "truncated" in err_str or "magic" in err_str:
                    try:
                        q_dest = safe_io.quarantine(MEMORY_PATH, reason=str(e))
                    except Exception as q_err:
                        _log.error(f"Quarantine failed: {q_err}", exc_info=True)

                _degraded_mode = True
                _degraded_reason = f"Memory decryption error ({e})."
                if q_dest:
                    _degraded_reason += f" Quarantined to: {q_dest}"
                _log.warning(f"ENTERED DEGRADED MODE: {_degraded_reason}")
                if _trim_notifier:
                    try:
                        q_dest_str = f" Arquivo em quarentena: {q_dest}" if q_dest else ""
                        _trim_notifier(f"SYS: Memory corrupted and no backup found. Running in DEGRADED MODE (disk writes blocked).{q_dest_str}")
                    except Exception:
                        pass
                return _empty_memory()

        # 2. Handle unencrypted JSON memory file
        _encryption_active = False
        try:
            data = safe_io.load_json_safe(
                MEMORY_PATH,
                max_bytes=5_000_000,
                max_depth=15,
                allowed_types=(dict,),
            )
        except Exception as e:
            _log.error(f"Primary memory load error: {e}", exc_info=True)
            q_dest = None
            try:
                q_dest = safe_io.quarantine(MEMORY_PATH, reason=str(e))
            except Exception as q_err:
                _log.error(f"Quarantine failed: {q_err}", exc_info=True)

            bak_path = MEMORY_PATH.with_suffix(MEMORY_PATH.suffix + ".bak")
            if bak_path.exists():
                try:
                    bak_data = safe_io.load_json_safe(
                        bak_path,
                        max_bytes=5_000_000,
                        max_depth=15,
                        allowed_types=(dict,),
                    )
                    if isinstance(bak_data, dict):
                        _log.info("Restored memory from backup (.bak).")
                        if _trim_notifier:
                            try:
                                _trim_notifier("SYS: Primary memory was corrupt; restored from backup (.bak).")
                            except Exception:
                                pass
                        _degraded_mode = False
                        _degraded_reason = ""
                        return _normalize_and_migrate(bak_data)
                except Exception as bak_err:
                    _log.error(f"Backup load also failed: {bak_err}", exc_info=True)

            _degraded_mode = True
            _degraded_reason = f"Corrupt memory file ({e}) and no valid backup available."
            if q_dest:
                _degraded_reason += f" Quarantined to: {q_dest}"
            _log.warning(f"ENTERED DEGRADED MODE: {_degraded_reason}")
            if _trim_notifier:
                try:
                    q_dest_str = f" Arquivo em quarentena: {q_dest}" if q_dest else ""
                    _trim_notifier(f"SYS: Memory corrupted and no backup found. Running in DEGRADED MODE (disk writes blocked).{q_dest_str}")
                except Exception:
                    pass
            return _empty_memory()

        version = data.get("schema_version")
        if version is None:
            _log.info("Migrating legacy memory file to schema_version 1.")
            data = _normalize_and_migrate(data)
            safe_io.save_atomic(MEMORY_PATH, data, keep_backup=True)
            _degraded_mode = False
            _degraded_reason = ""
            return data
        elif version > CURRENT_SCHEMA_VERSION:
            _degraded_mode = True
            _degraded_reason = f"Unknown future schema_version {version} (current is {CURRENT_SCHEMA_VERSION})."
            _log.warning(f"ENTERED DEGRADED MODE: {_degraded_reason}")
            if _trim_notifier:
                try:
                    _trim_notifier(f"SYS: Unknown memory schema version {version}. Running in DEGRADED MODE (disk writes blocked).")
                except Exception:
                    pass
            return _empty_memory()
        else:
            _degraded_mode = False
            _degraded_reason = ""
            return _normalize_and_migrate(data)

def _all_entries(memory: dict) -> list[tuple]:
    entries = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            if isinstance(entry, dict) and "value" in entry:
                entries.append((cat, key, entry))
    return entries


# Set by main.py so a trim can reach the activity log. Deleting something a
# person told you and mentioning it only on stdout is how a memory loses trust.
_trim_notifier = None


def set_trim_notifier(fn) -> None:
    """Register a callable(str) that surfaces trims to the user."""
    global _trim_notifier
    _trim_notifier = fn


def _trim_to_limit(memory: dict) -> dict:
    if len(json.dumps(memory, ensure_ascii=False)) <= MEMORY_MAX_CHARS:
        return memory
    entries = _all_entries(memory)
    entries.sort(key=lambda t: t[2].get("updated", "0000-00-00"))
    dropped = []
    for cat, key, _ in entries:
        if len(json.dumps(memory, ensure_ascii=False)) <= MEMORY_MAX_CHARS:
            break
        del memory[cat][key]
        dropped.append(f"{cat}/{key}")
        _log.info(f"Trimmed {cat}/{key}")
    if dropped and _trim_notifier:
        try:
            _trim_notifier(
                f"SYS: Memory full — forgot {len(dropped)} oldest entries "
                f"({', '.join(dropped[:3])}{'…' if len(dropped) > 3 else ''})"
            )
        except Exception:
            pass
    return memory

def save_memory(memory: dict, force_overwrite: bool = False) -> None:
    if not isinstance(memory, dict):
        return

    if _degraded_mode and not force_overwrite:
        _log.warning(f"save_memory BLOCKED due to degraded mode: {_degraded_reason}")
        from core import confirm
        if confirm.pending_title():
            return
        confirm.request(
            key="overwrite_degraded_memory",
            title="OVERWRITE CORRUPT MEMORY",
            detail=f"Memory is in degraded mode ({_degraded_reason}). Overwriting will replace disk contents with current in-memory state.",
            run=lambda: _force_save_memory(memory),
        )
        return

    _force_save_memory(memory)


def _force_save_memory(memory: dict) -> str:
    global _degraded_mode, _degraded_reason
    memory = _normalize_and_migrate(memory)
    memory = _trim_to_limit(memory)
    with _lock:
        pwd = crypto_store.get_session_master_password()
        should_encrypt = (_encryption_active or (MEMORY_PATH.exists() and crypto_store.is_encrypted_memory(MEMORY_PATH))) and bool(pwd)
        if should_encrypt:
            # Re-use active session DEK with a fresh data nonce if file already exists
            session_dek = crypto_store.get_session_dek()
            existing_header = None
            if session_dek and MEMORY_PATH.exists() and crypto_store.is_encrypted_memory(MEMORY_PATH):
                try:
                    with open(MEMORY_PATH, "rb") as f:
                        hdr = f.read(crypto_store.HEADER_TOTAL_LEN)
                    if len(hdr) == crypto_store.HEADER_TOTAL_LEN and hdr.startswith(crypto_store.MAGIC):
                        existing_header = hdr
                except Exception:
                    existing_header = None

            if session_dek and existing_header:
                payload_bytes = crypto_store.encrypt_memory(memory, dek=session_dek, existing_header=existing_header)
            else:
                payload_bytes = crypto_store.encrypt_memory(memory, password=pwd)

            crypto_store.save_atomic_bytes(MEMORY_PATH, payload_bytes, keep_backup=True)
        else:
            safe_io.save_atomic(MEMORY_PATH, memory, keep_backup=True)
        _degraded_mode = False
        _degraded_reason = ""
    return "Memory saved."


def set_password_provider(fn: Optional[Callable[[], Optional[str]]]) -> None:
    """Register a callback that requests master password when encrypted memory is locked."""
    global _password_provider
    _password_provider = fn


def is_encryption_enabled() -> bool:
    """Return True if memory on disk is encrypted or if encryption is actively enabled."""
    if _encryption_active and crypto_store.get_session_master_password():
        return True
    return MEMORY_PATH.exists() and crypto_store.is_encrypted_memory(MEMORY_PATH)


def enable_encryption(password: str) -> None:
    """
    Enable envelope encryption with the specified master password.
    Migrates existing unencrypted memory with prior backup.
    """
    global _encryption_active
    if not password:
        raise ValueError("Master password cannot be empty.")
    with _lock:
        crypto_store.set_session_master_password(password)
        _encryption_active = True
        if MEMORY_PATH.exists() and not crypto_store.is_encrypted_memory(MEMORY_PATH):
            crypto_store.migrate_unencrypted_to_encrypted(
                unencrypted_path=MEMORY_PATH,
                encrypted_path=MEMORY_PATH,
                password=password,
            )
        else:
            mem = load_memory()
            _force_save_memory(mem)


def disable_encryption() -> None:
    """Disable active encryption state in memory (primarily for testing and session reset)."""
    global _encryption_active
    _encryption_active = False
    crypto_store.clear_session_master_password()


def change_master_password(old_password: str, new_password: str) -> None:
    """Change the master password by re-wrapping the DEK."""
    if not MEMORY_PATH.exists() or not crypto_store.is_encrypted_memory(MEMORY_PATH):
        raise ValueError("Memory is not currently encrypted.")
    with _lock:
        raw_bytes = MEMORY_PATH.read_bytes()
        new_payload = crypto_store.change_password(raw_bytes, old_password, new_password)
        crypto_store.save_atomic_bytes(MEMORY_PATH, new_payload, keep_backup=True)
        crypto_store.set_session_master_password(new_password)
        _log.info("Master password successfully changed (DEK re-wrapped).")


def export_encrypted_backup(dest_path: Path | str, password: Optional[str] = None) -> Path:
    """
    Export an encrypted memory backup to dest_path.
    Explicit notice: Without the master password, this backup is mathematically unrecoverable.
    """
    with _lock:
        mem = load_memory()
        pwd = password or crypto_store.get_session_master_password()
        if not pwd:
            raise ValueError("Master password required to export encrypted backup.")
        encrypted_bytes = crypto_store.encrypt_memory(mem, pwd)
        dest = crypto_store.export_backup(encrypted_bytes, dest_path)
        if _trim_notifier:
            try:
                _trim_notifier(f"SYS: Backup criptografado exportado para {dest.name}. ATENÇÃO: Sem a senha os dados são irrecuperáveis.")
            except Exception:
                pass
        return dest


def import_encrypted_backup(src_path: Path | str, password: str) -> None:
    """Import and decrypt an encrypted memory backup, replacing current memory."""
    with _lock:
        imported_data = crypto_store.import_backup(src_path, password)
        crypto_store.set_session_master_password(password)
        _force_save_memory(imported_data)
        if _trim_notifier:
            try:
                _trim_notifier("SYS: Backup criptografado importado com sucesso.")
            except Exception:
                pass


def _truncate_value(val: str) -> str:
    if isinstance(val, str) and len(val) > MAX_VALUE_LENGTH:
        return val[:MAX_VALUE_LENGTH].rstrip() + "…"
    return val


def _recursive_update(target: dict, updates: dict) -> bool:
    changed = False
    for key, value in updates.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, dict) and "value" not in value:
            if key not in target or not isinstance(target[key], dict):
                target[key] = {}
                changed = True
            if _recursive_update(target[key], value):
                changed = True
        else:
            new_val  = _truncate_value(str(value["value"] if isinstance(value, dict) else value))
            entry    = {"value": new_val, "updated": datetime.now().strftime("%Y-%m-%d")}
            existing = target.get(key, {})
            if not isinstance(existing, dict) or existing.get("value") != new_val:
                target[key] = entry
                changed = True
    return changed


def update_memory(memory_update: dict) -> dict:
    if not isinstance(memory_update, dict) or not memory_update:
        return load_memory()
    memory = load_memory()
    if _recursive_update(memory, memory_update):
        save_memory(memory)
        _log.info(f"Saved: {list(memory_update.keys())}")
    return memory

def _entry_value(entry) -> str:
    """Accept both the {'value': ..., 'updated': ...} shape and a bare string,
    because early versions of the store wrote plain strings."""
    if isinstance(entry, dict):
        return str(entry.get("value", "") or "").strip()
    return str(entry or "").strip()


def _pretty(key: str) -> str:
    return key.replace("_", " ").strip()


# Identity is always in the prompt; these categories compete for the remaining
# budget by recency.
_CATEGORY_LABELS = {
    "preferences":   "Preferences",
    "projects":      "Active projects / goals",
    "relationships": "People in their life",
    "wishes":        "Wishes / plans",
    "notes":         "Notes",
}

_IDENTITY_FIELDS = ["name", "age", "birthday", "city", "job",
                    "language", "school", "nationality"]


def format_memory_for_prompt(memory: dict | None) -> str:
    """Build the memory block that goes into the system prompt.

    This used to dump everything. It now sends three things:

      1. IDENTITY  - always, in full. It is small, and it is wrong for the
         assistant to have to look up your name.
      2. RECENT    - the most recently updated entries from every other
         category, up to PROMPT_CORE_CHARS. Recency is the cheapest useful
         relevance signal available without embeddings.
      3. AN INDEX  - the *keys* of everything else, values omitted.

    Point 3 is what makes recall work at all. A model cannot decide to look
    something up if it does not know the thing exists: with only points 1 and 2,
    "who is Ayse?" would get "I don't know" while ayse_sister sat on disk
    unread. The index costs a few hundred characters and turns recall from a
    gamble into a lookup.

    Net effect on latency: this block is SMALLER than the old full dump, so
    every session connects with fewer tokens. Occasionally the model spends one
    extra round trip on recall_memory - covered by the acknowledgment it
    already speaks before any slow step."""
    if not memory:
        return ""

    core_lines: list[str] = []

    # 1. Identity - always, in full
    identity = memory.get("identity", {}) or {}
    for field in _IDENTITY_FIELDS:
        val = _entry_value(identity.get(field))
        if not val:
            continue
        if field == "language":
            # Labelled as an observation, not a setting. A bare "Language:
            # English" line written months ago reads like a standing order and
            # was one of the reasons a Turkish question came back in English.
            core_lines.append(
                f"Has spoken to you in: {val} (an observation about the past — "
                f"always answer in the language of their CURRENT message)")
        else:
            core_lines.append(f"{field.title()}: {val}")
    for key, entry in identity.items():
        if key in _IDENTITY_FIELDS:
            continue
        val = _entry_value(entry)
        if val:
            core_lines.append(f"{_pretty(key).title()}: {val}")

    # 2. Everything else, most recently updated first
    rest: list[tuple[str, str, str, str]] = []   # (updated, cat, key, value)
    for cat in _CATEGORY_LABELS:
        for key, entry in (memory.get(cat, {}) or {}).items():
            val = _entry_value(entry)
            if not val:
                continue
            updated = (entry.get("updated", "") if isinstance(entry, dict) else "") or "0000-00-00"
            rest.append((updated, cat, key, val))
    rest.sort(key=lambda t: t[0], reverse=True)

    used    = sum(len(l) + 1 for l in core_lines)
    shown: dict[str, list[str]] = {}
    overflow: dict[str, list[str]] = {}

    # Recency decides order, but no single category may take the whole budget.
    # Without the cap, someone with forty stored preferences gets a prompt that
    # is forty preferences and not one person's name — the categories that
    # matter most in conversation are also the ones that change least often, so
    # pure recency systematically buries them.
    per_cat_used: dict[str, int] = {}
    for _updated, cat, key, val in rest:
        line = f"  - {_pretty(key).title()}: {val}"
        if (per_cat_used.get(cat, 0) < PROMPT_MAX_PER_CATEGORY
                and used + len(line) + 1 <= PROMPT_CORE_CHARS):
            shown.setdefault(cat, []).append(line)
            per_cat_used[cat] = per_cat_used.get(cat, 0) + 1
            used += len(line) + 1
        else:
            overflow.setdefault(cat, []).append(_pretty(key))

    # The index is a table of contents, so it is interleaved across categories
    # rather than continuing in recency order. Sorted by recency it would list
    # twenty-four preferences before the first relationship, and the one entry
    # the index exists for — the old fact the model has no other way to know
    # about — would fall off the end.
    indexed: list[str] = []
    if overflow:
        cats  = [c for c in _CATEGORY_LABELS if overflow.get(c)]
        cursor = {c: 0 for c in cats}
        while cats:
            for cat in list(cats):
                i = cursor[cat]
                if i >= len(overflow[cat]):
                    cats.remove(cat)
                    continue
                indexed.append(overflow[cat][i])
                cursor[cat] = i + 1

    for cat, label in _CATEGORY_LABELS.items():
        if shown.get(cat):
            core_lines.append("")
            core_lines.append(f"{label}:")
            core_lines.extend(shown[cat])

    if not core_lines and not indexed:
        return ""

    out = [
        "[WHAT YOU KNOW ABOUT THIS PERSON — use naturally, never recite like a list]",
        *core_lines,
    ]

    # 3. The index of what is on disk but not in this prompt
    if indexed:
        budget, names = PROMPT_INDEX_CHARS, []
        for n in indexed:
            if budget - len(n) - 2 < 0:
                break
            names.append(n)
            budget -= len(n) + 2
        if names:
            out.append("")
            out.append(
                "[ALSO REMEMBERED — values not shown here. Call recall_memory "
                "with a keyword to read any of these before saying you do not know]"
            )
            out.append(", ".join(names)
                       + (f" (+{len(indexed) - len(names)} more)"
                          if len(indexed) > len(names) else ""))

    raw_memory = "\n".join(out)
    return prompt_safety.wrap_untrusted(raw_memory, rotulo="memoria_do_usuario", max_chars=4000) + "\n"


# ── Recall ────────────────────────────────────────────────────────────────────

def _score(query_words: list[str], cat: str, key: str, value: str) -> int:
    """Cheap lexical relevance. No embeddings, no network, no model call - this
    runs in well under a millisecond, which is the entire point: recall must
    cost one model round trip, never two."""
    hay_key = _pretty(key).lower()
    hay_val = value.lower()
    score   = 0
    for w in query_words:
        if not w:
            continue
        if w == hay_key:
            score += 10
        elif w in hay_key:
            score += 6
        if w in hay_val:
            score += 3
        if w in cat:
            score += 1
    return score


def search_memory(query: str, limit: int = 8) -> str:
    """Find stored facts matching `query`. Backs the recall_memory tool.

    An empty query is treated as "show me everything you know", capped - the
    model asks that when the user says "what do you remember about me?"."""
    memory = load_memory()
    words  = [w for w in re.split(r"[^\w]+", (query or "").lower()) if len(w) > 1]

    rows: list[tuple[int, str, str, str]] = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue                     # skip 'sessions', which is a list
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            s = _score(words, cat, key, val) if words else 1
            if s > 0:
                rows.append((s, cat, key, val))

    if not rows:
        return (f"Nothing stored about '{query}'." if query
                else "I have not stored anything about this person yet.")

    rows.sort(key=lambda r: (-r[0], r[2]))
    lines = [f"{cat}/{_pretty(key)}: {val}" for _s, cat, key, val in rows[:max(1, limit)]]
    head  = (f"Stored facts matching '{query}':" if query
             else "Everything currently stored:")
    more  = (f"\n(+{len(rows) - len(lines)} more — search with a narrower keyword)"
             if len(rows) > len(lines) else "")
    return head + "\n" + "\n".join(lines) + more


def all_entries_for_ui() -> list[dict]:
    """Flat list for the memory panel: what JARVIS knows, and when it learned it.
    Sorted newest first so the panel opens on what changed most recently."""
    memory = load_memory()
    rows = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            rows.append({
                "category": cat,
                "key":      key,
                "value":    val,
                "updated":  (entry.get("updated", "") if isinstance(entry, dict) else ""),
            })
    rows.sort(key=lambda r: (r["updated"] or "0000-00-00"), reverse=True)
    return rows

def remember(key: str, value: str, category: str = "notes") -> str:
    valid = {"identity", "preferences", "projects", "relationships", "wishes", "notes"}
    if category not in valid:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def forget(key: str, category: str = "notes") -> str:
    memory = load_memory()
    cat    = memory.get(category, {})
    if key not in cat:
        return f"Not found: {category}/{key}"

    val = _entry_value(cat[key])

    def _do_forget() -> str:
        mem = load_memory()
        c   = mem.get(category, {})
        if key in c:
            del c[key]
            mem[category] = c
            save_memory(mem)
            _log.info(f"Forgotten: {category}/{key}")
            return f"Forgotten: {category}/{key}"
        return f"Not found: {category}/{key}"

    from core import confirm
    return confirm.request(
        key=f"forget_{category}_{key}",
        title=f"FORGET MEMORY: {category}/{key}",
        detail=f"Erase memory entry '{category}/{key}' (Value: {val})?",
        run=_do_forget,
    )


forget_memory = forget


# ── Session memory ─────────────────────────────────────────────────────────────

_SESSION_MAX = 3   # safety cap — in practice 0-1 entries after pop


def save_session_summary(summary: str, language: str = "") -> None:
    """Append a 1-2 sentence session summary to long_term.json['sessions']."""
    summary = (summary or "").strip()
    if not summary:
        return
    memory   = load_memory()
    sessions = memory.get("sessions", [])
    if not isinstance(sessions, list):
        sessions = []
    entry: dict = {
        "date":    datetime.now().strftime("%Y-%m-%d"),
        "summary": summary[:280],
    }
    if language:
        entry["language"] = language
    sessions.append(entry)
    memory["sessions"] = sessions[-_SESSION_MAX:]
    save_memory(memory)
    _log.info(f"Session saved ({entry['date']}): {summary[:60]}…")


def pop_last_session() -> dict | None:
    """
    Return AND remove the most recent session entry.
    Calling this consumes the entry so it is never repeated in future briefings.
    """
    with _lock:
        if not MEMORY_PATH.exists():
            return None
        try:
            memory = load_memory()
            sessions = memory.get("sessions", [])
            if not isinstance(sessions, list) or not sessions:
                return None
            entry = sessions.pop()          # remove the last entry
            memory["sessions"] = sessions
            save_memory(memory)
            return entry
        except Exception as e:
            _log.error(f"pop_last_session error: {e}", exc_info=True)
            return None