"""
core/crypto_store.py — Portable envelope encryption for JARVIS long-term memory.

Guarantees:
- AES-256-GCM authenticated encryption for data payload and key wrapping.
- DEK (Data Encryption Key): 256-bit cryptographic random key generated per file.
- KEK (Key Encryption Key): Derived from master password via Scrypt with random 256-bit salt.
- Header authenticated as AAD (Additional Authenticated Data); any header or payload tampering
  is immediately detected via GCM authentication tag.
- Password change re-wraps the DEK without requiring plaintext storage.
- Never persists master password or DEK to disk; strictly memory-only.
- Export / import functions for portable backup with clear warnings.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import time
from pathlib import Path
from typing import Any, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from core.logger import get_logger

_log = get_logger("crypto_store")


def save_atomic_bytes(target_path: Path | str, content: bytes, keep_backup: bool = True) -> Path:
    """
    Atomically save raw binary content to target_path using a temporary file in the same directory,
    fsync, and os.replace. Preserves one .bak file if keep_backup=True and target exists.
    """
    target = Path(target_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with open(tmp_path, "wb") as f:
            f.write(content)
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

MAGIC: bytes = b"JLV_ENC\x01"
CURRENT_VERSION: int = 1

# KDF Parameters for Scrypt
KDF_ALGO_SCRYPT: int = 1
SCRYPT_N: int = 131072  # CPU/memory cost parameter (2^17)
SCRYPT_R: int = 8       # Block size parameter
SCRYPT_P: int = 1       # Parallelization parameter
SALT_LEN: int = 32      # 256-bit salt
NONCE_LEN: int = 12     # 96-bit nonce for AES-GCM
DEK_LEN: int = 32       # 256-bit DEK
WRAPPED_DEK_LEN: int = 48  # 32 bytes ciphertext + 16 bytes GCM tag

# Header binary format:
# MAGIC (8B) + VERSION (2B) + KDF_ID (1B) + N (4B) + R (4B) + P (4B) + SALT (32B) +
# WRAPPED_DEK_NONCE (12B) + WRAPPED_DEK (48B) + DATA_NONCE (12B)
# Total header length = 8 + 2 + 1 + 4 + 4 + 4 + 32 + 12 + 48 + 12 = 127 bytes
HEADER_FORMAT_PREFIX: str = ">8s H B I I I"
HEADER_PREFIX_LEN: int = struct.calcsize(HEADER_FORMAT_PREFIX)  # 8 + 2 + 1 + 4 + 4 + 4 = 23 bytes
HEADER_KEY_PREFIX_LEN: int = HEADER_PREFIX_LEN + SALT_LEN + NONCE_LEN + WRAPPED_DEK_LEN  # 115 bytes
HEADER_TOTAL_LEN: int = HEADER_KEY_PREFIX_LEN + NONCE_LEN  # 127 bytes

# In-memory only session password & DEK store (volatile RAM)
_session_master_password: Optional[str] = None
_session_dek: Optional[bytes] = None


class DecryptionError(Exception):
    """Base exception for crypto_store failures."""
    pass


class InvalidPasswordError(DecryptionError):
    """Raised when password/tag verification indicates an incorrect master password."""
    pass


class CorruptedDataError(DecryptionError):
    """Raised when header tampering, bad magic, invalid version, or ciphertext corruption is detected."""
    pass


def set_session_master_password(password: Optional[str]) -> None:
    """Store master password in volatile memory for the active process lifetime."""
    global _session_master_password
    _session_master_password = str(password) if password is not None else None


def get_session_master_password() -> Optional[str]:
    """Retrieve master password from volatile memory if set."""
    return _session_master_password


def set_session_dek(dek: Optional[bytes]) -> None:
    """Store unwrapped DEK in volatile memory for the active process lifetime."""
    global _session_dek
    _session_dek = bytes(dek) if dek is not None else None


def get_session_dek() -> Optional[bytes]:
    """Retrieve unwrapped DEK from volatile memory if set."""
    return _session_dek


def clear_session_master_password() -> None:
    """Clear master password and session DEK from volatile memory."""
    global _session_master_password, _session_dek
    _session_master_password = None
    _session_dek = None


def is_encrypted_memory(source: bytes | Path | str) -> bool:
    """Check if the given data or file starts with the encryption magic bytes."""
    try:
        if isinstance(source, (str, Path)):
            p = Path(source)
            if not p.exists() or not p.is_file():
                return False
            with open(p, "rb") as f:
                prefix = f.read(len(MAGIC))
                return prefix == MAGIC
        elif isinstance(source, (bytes, bytearray)):
            return bytes(source[:len(MAGIC)]) == MAGIC
    except Exception:
        pass
    return False


def _derive_kek(password: str, salt: bytes, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    """Derive a 256-bit Key Encryption Key (KEK) using Scrypt."""
    kdf = Scrypt(
        salt=salt,
        length=DEK_LEN,
        n=n,
        r=r,
        p=p,
        backend=default_backend(),
    )
    return kdf.derive(password.encode("utf-8"))


def _wrap_dek(dek: bytes, kek: bytes, nonce: bytes) -> bytes:
    """Wrap (encrypt) the DEK with the KEK using AES-256-GCM."""
    aesgcm = AESGCM(kek)
    return aesgcm.encrypt(nonce, dek, None)


def _unwrap_dek(wrapped_dek: bytes, kek: bytes, nonce: bytes) -> bytes:
    """Unwrap (decrypt) the DEK with the KEK using AES-256-GCM."""
    aesgcm = AESGCM(kek)
    try:
        return aesgcm.decrypt(nonce, wrapped_dek, None)
    except InvalidTag as e:
        raise InvalidPasswordError("Invalid password or corrupted key header.") from e


def encrypt_memory(
    memory_data: dict[str, Any],
    password: Optional[str] = None,
    dek: Optional[bytes] = None,
    existing_header: Optional[bytes] = None,
) -> bytes:
    """
    Encrypt memory data dictionary into an envelope-encrypted binary payload.

    If existing_header and dek are provided:
      Reuses the key header (prefix + salt + wrapped DEK, 115 bytes) and the existing DEK,
      generating a brand new 12-byte data nonce. This avoids repeating Scrypt KDF
      on every save while guaranteeing that the AES-GCM data nonce is unique per write.
      The entire new 127-byte header is authenticated as AAD.

    Otherwise:
      Generates or uses DEK, derives KEK via Scrypt, wraps DEK, generates new data nonce,
      and caches the DEK in volatile session memory.
    """
    json_bytes = json.dumps(memory_data, ensure_ascii=False, indent=2).encode("utf-8")

    # Fast path: existing key header (first 115 bytes) and unwrapped DEK
    if existing_header and len(existing_header) >= HEADER_KEY_PREFIX_LEN and dek and len(dek) == DEK_LEN:
        key_header = existing_header[:HEADER_KEY_PREFIX_LEN]
        data_nonce = os.urandom(NONCE_LEN)
        header = key_header + data_nonce
        assert len(header) == HEADER_TOTAL_LEN

        aesgcm_data = AESGCM(dek)
        ciphertext_and_tag = aesgcm_data.encrypt(data_nonce, json_bytes, associated_data=header)
        return header + ciphertext_and_tag

    # Full derivation path (creation or explicit password):
    if not password:
        raise ValueError("Master password cannot be empty for envelope encryption derivation.")

    active_dek = dek if (dek and len(dek) == DEK_LEN) else os.urandom(DEK_LEN)
    salt = os.urandom(SALT_LEN)
    wrapped_dek_nonce = os.urandom(NONCE_LEN)
    data_nonce = os.urandom(NONCE_LEN)

    kek = _derive_kek(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    wrapped_dek = _wrap_dek(active_dek, kek, wrapped_dek_nonce)

    header_prefix = struct.pack(
        HEADER_FORMAT_PREFIX,
        MAGIC,
        CURRENT_VERSION,
        KDF_ALGO_SCRYPT,
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
    )
    header = header_prefix + salt + wrapped_dek_nonce + wrapped_dek + data_nonce
    assert len(header) == HEADER_TOTAL_LEN

    aesgcm_data = AESGCM(active_dek)
    ciphertext_and_tag = aesgcm_data.encrypt(data_nonce, json_bytes, associated_data=header)

    set_session_dek(active_dek)
    return header + ciphertext_and_tag


def decrypt_memory(payload_bytes: bytes, password: str) -> dict[str, Any]:
    """
    Decrypt an envelope-encrypted memory payload using the master password.
    Validates version, verifies header AAD integrity, and decodes the memory JSON.
    """
    if not password:
        raise DecryptionError("Master password required to decrypt memory.")

    if len(payload_bytes) < HEADER_TOTAL_LEN + 16:  # header + at least 16 bytes GCM tag
        raise CorruptedDataError("Encrypted payload truncated or too small.")

    header = payload_bytes[:HEADER_TOTAL_LEN]
    ciphertext_and_tag = payload_bytes[HEADER_TOTAL_LEN:]

    # Parse header prefix
    magic, version, kdf_id, n, r, p = struct.unpack(
        HEADER_FORMAT_PREFIX,
        header[:HEADER_PREFIX_LEN],
    )

    if magic != MAGIC:
        raise CorruptedDataError(f"Invalid magic bytes in memory header: {magic!r}")

    if version > CURRENT_VERSION:
        raise CorruptedDataError(
            f"Unsupported or future encryption version {version} (current supported is {CURRENT_VERSION})."
        )

    if kdf_id != KDF_ALGO_SCRYPT:
        raise CorruptedDataError(f"Unsupported KDF algorithm ID: {kdf_id}")

    # Extract salt, nonces, and wrapped DEK
    offset = HEADER_PREFIX_LEN
    salt = header[offset:offset + SALT_LEN]
    offset += SALT_LEN
    wrapped_dek_nonce = header[offset:offset + NONCE_LEN]
    offset += NONCE_LEN
    wrapped_dek = header[offset:offset + WRAPPED_DEK_LEN]
    offset += WRAPPED_DEK_LEN
    data_nonce = header[offset:offset + NONCE_LEN]

    # Derive KEK and unwrap DEK
    try:
        kek = _derive_kek(password, salt, n, r, p)
        dek = _unwrap_dek(wrapped_dek, kek, wrapped_dek_nonce)
        set_session_dek(dek)
    except InvalidPasswordError:
        raise
    except Exception as e:
        raise CorruptedDataError(f"Invalid password or corrupted key header: {e}") from e

    # Decrypt data payload verifying AAD
    try:
        aesgcm_data = AESGCM(dek)
        plaintext_bytes = aesgcm_data.decrypt(data_nonce, ciphertext_and_tag, associated_data=header)
    except InvalidTag as it:
        raise CorruptedDataError("Authentication tag mismatch: data or header has been tampered with.") from it

    # Parse JSON
    try:
        data = json.loads(plaintext_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise CorruptedDataError("Root decrypted content must be a JSON object.")
        return data
    except CorruptedDataError:
        raise
    except Exception as je:
        raise CorruptedDataError(f"Corrupt JSON inside decrypted memory: {je}") from je


def change_password(payload_bytes: bytes, old_password: str, new_password: str) -> bytes:
    """
    Rotate the master password by unwrapping the DEK with old_password
    and re-wrapping it under a new KEK derived from new_password.
    Re-encrypts the data payload with a new data nonce and new header AAD.
    """
    if not new_password:
        raise ValueError("New master password cannot be empty.")

    # 1. First decrypt existing data to verify old password and integrity
    memory_data = decrypt_memory(payload_bytes, old_password)

    # 2. Extract existing DEK
    header = payload_bytes[:HEADER_TOTAL_LEN]
    _, _, _, n, r, p = struct.unpack(HEADER_FORMAT_PREFIX, header[:HEADER_PREFIX_LEN])
    offset = HEADER_PREFIX_LEN
    salt = header[offset:offset + SALT_LEN]
    offset += SALT_LEN
    wrapped_dek_nonce = header[offset:offset + NONCE_LEN]
    offset += NONCE_LEN
    wrapped_dek = header[offset:offset + WRAPPED_DEK_LEN]

    old_kek = _derive_kek(old_password, salt, n, r, p)
    dek = _unwrap_dek(wrapped_dek, old_kek, wrapped_dek_nonce)

    # 3. Generate new salt and nonces
    new_salt = os.urandom(SALT_LEN)
    new_wrapped_dek_nonce = os.urandom(NONCE_LEN)
    new_data_nonce = os.urandom(NONCE_LEN)

    # 4. Wrap existing DEK with new KEK
    new_kek = _derive_kek(new_password, new_salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    new_wrapped_dek = _wrap_dek(dek, new_kek, new_wrapped_dek_nonce)

    # 5. Build new header
    new_header_prefix = struct.pack(
        HEADER_FORMAT_PREFIX,
        MAGIC,
        CURRENT_VERSION,
        KDF_ALGO_SCRYPT,
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
    )
    new_header = (
        new_header_prefix
        + new_salt
        + new_wrapped_dek_nonce
        + new_wrapped_dek
        + new_data_nonce
    )

    # 6. Re-encrypt payload with same DEK under new header AAD
    json_bytes = json.dumps(memory_data, ensure_ascii=False, indent=2).encode("utf-8")
    aesgcm_data = AESGCM(dek)
    new_ciphertext = aesgcm_data.encrypt(new_data_nonce, json_bytes, associated_data=new_header)

    set_session_dek(dek)
    return new_header + new_ciphertext


def migrate_unencrypted_to_encrypted(
    unencrypted_path: Path | str,
    encrypted_path: Path | str,
    password: str,
) -> None:
    """
    Safely migrate an unencrypted JSON memory file to encrypted envelope format:
    1. Mandatory backup of the unencrypted file.
    2. Write encrypted content to destination.
    3. Verify decryption in memory before finalizing.
    """
    src = Path(unencrypted_path).resolve()
    dest = Path(encrypted_path).resolve()

    if not src.exists():
        raise FileNotFoundError(f"Unencrypted memory file not found: {src}")

    from core import safe_io
    # 1. Load unencrypted data
    data = safe_io.load_json_safe(src, max_bytes=5_000_000, allowed_types=(dict,))

    # 2. Encrypt
    encrypted_bytes = encrypt_memory(data, password)

    # 3. Pre-write self-verification
    decrypted_check = decrypt_memory(encrypted_bytes, password)
    if decrypted_check != data:
        raise DecryptionError("Integrity self-verification failed during migration.")

    # 4. Mandatory backup of original plain file
    bak_path = src.with_suffix(src.suffix + ".pre_encrypt.bak")
    shutil.copy2(src, bak_path)

    # 5. Atomic save of encrypted binary
    save_atomic_bytes(dest, encrypted_bytes, keep_backup=True)
    _log.info(f"Memory successfully migrated to encrypted envelope at '{dest}'.")


def export_backup(payload_bytes: bytes, dest_path: Path | str) -> Path:
    """
    Export an encrypted memory backup to dest_path.
    Explicit warning: Without the master password, this backup is mathematically unrecoverable.
    """
    p = Path(dest_path).resolve()
    if not is_encrypted_memory(payload_bytes):
        raise ValueError("Cannot export unencrypted memory as encrypted backup.")
    save_atomic_bytes(p, payload_bytes, keep_backup=False)
    _log.info(f"Encrypted memory backup exported to '{p}'. (WARNING: Password required to restore).")
    return p


def import_backup(src_path: Path | str, password: str) -> dict[str, Any]:
    """
    Import and decrypt an encrypted memory backup file from src_path.
    Explicit warning: Without the correct master password, restoration is impossible.
    """
    p = Path(src_path).resolve()
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Backup file not found: {p}")
    raw_bytes = p.read_bytes()
    if not is_encrypted_memory(raw_bytes):
        raise ValueError(f"File '{p.name}' is not an encrypted JARVIS memory envelope.")
    return decrypt_memory(raw_bytes, password)
