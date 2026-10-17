"""
tests/test_crypto_store.py — Tests for memory envelope encryption,
AES-256-GCM, Scrypt KEK derivation, DEK wrapping, AAD verification,
tamper detection, password rotation, migration, and portability.
"""

import shutil
import pytest

from core import crypto_store
from core.crypto_store import (
    MAGIC,
    DecryptionError,
    encrypt_memory,
    decrypt_memory,
    change_password,
    is_encrypted_memory,
    migrate_unencrypted_to_encrypted,
)
from memory import memory_manager


@pytest.fixture(autouse=True)
def clean_crypto_state():
    memory_manager.disable_encryption()
    memory_manager.set_password_provider(None)
    yield
    memory_manager.disable_encryption()
    memory_manager.set_password_provider(None)


@pytest.fixture
def sample_memory():
    return {
        "schema_version": 1,
        "identity": {"name": {"value": "Tony Stark", "updated": "2026-10-17"}},
        "preferences": {"ai": {"value": "JARVIS", "updated": "2026-10-17"}},
        "projects": {"mark_lv": {"value": "Iron Man armor", "updated": "2026-10-17"}},
        "relationships": {"pepper": {"value": "CEO", "updated": "2026-10-17"}},
        "wishes": {},
        "notes": {},
    }


def test_round_trip_encryption_and_decryption(sample_memory):
    """Data encrypted with a password must decrypt back to identical data."""
    import struct
    password = "SuperSecretMasterPassword123!"
    ciphertext = encrypt_memory(sample_memory, password)

    assert isinstance(ciphertext, bytes)
    assert ciphertext.startswith(MAGIC)
    assert len(ciphertext) > 127  # header (127 bytes) + encrypted payload

    # Verify header parameters match Scrypt N=2^17 (131072), r=8, p=1
    magic, version, kdf_id, n, r, p = struct.unpack(
        crypto_store.HEADER_FORMAT_PREFIX,
        ciphertext[:crypto_store.HEADER_PREFIX_LEN],
    )
    assert magic == MAGIC
    assert version == crypto_store.CURRENT_VERSION
    assert kdf_id == crypto_store.KDF_ALGO_SCRYPT
    assert n == 131072  # 2^17
    assert r == 8
    assert p == 1
    assert crypto_store.SCRYPT_N == 131072
    assert crypto_store.SCRYPT_R == 8
    assert crypto_store.SCRYPT_P == 1

    decrypted = decrypt_memory(ciphertext, password)
    assert decrypted == sample_memory
    assert decrypted["identity"]["name"]["value"] == "Tony Stark"


def test_wrong_password_fails_decryption(sample_memory):
    """Decrypting with an incorrect password must raise DecryptionError without leaking data."""
    password = "CorrectPassword123"
    ciphertext = encrypt_memory(sample_memory, password)

    with pytest.raises(DecryptionError, match="Invalid password or corrupted"):
        decrypt_memory(ciphertext, "WrongPassword456")


def test_header_tampering_detected_via_aad(sample_memory):
    """
    Any tampering with the header (magic, version, salt, wrapped DEK) must fail
    authentication because the header is passed as AAD into AES-256-GCM.
    """
    password = "MasterPassword_AAD_Test"
    ciphertext = bytearray(encrypt_memory(sample_memory, password))

    # Tamper with byte in magic
    corrupt_magic = bytearray(ciphertext)
    corrupt_magic[0] ^= 0xFF
    with pytest.raises(DecryptionError):
        decrypt_memory(bytes(corrupt_magic), password)

    # Tamper with byte in KDF salt (offset 23 to 55)
    corrupt_salt = bytearray(ciphertext)
    corrupt_salt[30] ^= 0xFF
    with pytest.raises(DecryptionError):
        decrypt_memory(bytes(corrupt_salt), password)

    # Tamper with byte in wrapped DEK nonce or ciphertext
    corrupt_wrapped_dek = bytearray(ciphertext)
    corrupt_wrapped_dek[70] ^= 0xFF
    with pytest.raises(DecryptionError):
        decrypt_memory(bytes(corrupt_wrapped_dek), password)


def test_payload_tampering_detected(sample_memory):
    """Modifying even 1 byte in the data ciphertext or tag must fail decryption."""
    password = "MasterPassword_Payload_Test"
    ciphertext = bytearray(encrypt_memory(sample_memory, password))

    # Tamper near the end of payload
    ciphertext[-5] ^= 0x01
    with pytest.raises(DecryptionError):
        decrypt_memory(bytes(ciphertext), password)


def test_truncated_file_fails_safely(sample_memory):
    """Truncated encrypted files must be safely rejected without unhandled crash."""
    password = "MasterPassword_Truncated_Test"
    ciphertext = encrypt_memory(sample_memory, password)

    # Truncate before header end
    with pytest.raises(DecryptionError):
        decrypt_memory(ciphertext[:50], password)

    # Truncate in payload
    with pytest.raises(DecryptionError):
        decrypt_memory(ciphertext[:-20], password)


def test_future_version_rejected(sample_memory):
    """A file stamped with a future format version must be rejected safely."""
    password = "MasterPassword_Version_Test"
    ciphertext = bytearray(encrypt_memory(sample_memory, password))

    # Offset 8: version (uint16 big-endian) -> change to 999
    ciphertext[8] = 0x03
    ciphertext[9] = 0xE7
    with pytest.raises(DecryptionError, match="Unsupported or future encryption version"):
        decrypt_memory(bytes(ciphertext), password)


def test_password_rotation_rewraps_dek_without_data_corruption(sample_memory):
    """
    Changing the master password rewraps the same DEK under a new KEK.
    The data must then be accessible only with the new password.
    """
    old_pwd = "OldMasterPassword1"
    new_pwd = "NewMasterPassword2"

    original_encrypted = encrypt_memory(sample_memory, old_pwd)
    reencrypted = change_password(original_encrypted, old_password=old_pwd, new_password=new_pwd)

    # Old password no longer works
    with pytest.raises(DecryptionError):
        decrypt_memory(reencrypted, old_pwd)

    # New password decrypts successfully
    decrypted = decrypt_memory(reencrypted, new_pwd)
    assert decrypted == sample_memory


def test_portability_move_folder(tmp_path, sample_memory):
    """
    Portable encryption: An encrypted memory file moved or copied to a completely
    different directory or machine can be opened with the master password.
    """
    password = "PortableMasterPassword!"
    encrypted_bytes = encrypt_memory(sample_memory, password)

    dir_a = tmp_path / "machine_a"
    dir_a.mkdir()
    file_a = dir_a / "long_term.enc"
    file_a.write_bytes(encrypted_bytes)

    dir_b = tmp_path / "machine_b" / "nested" / "new_env"
    dir_b.mkdir(parents=True)
    file_b = dir_b / "long_term.enc"
    shutil.copy2(file_a, file_b)

    # Read from machine B
    data_b = file_b.read_bytes()
    assert is_encrypted_memory(data_b)
    decrypted_b = decrypt_memory(data_b, password)
    assert decrypted_b == sample_memory


def test_nonces_never_repeated(sample_memory):
    """Two successive encryptions of the exact same data must use distinct nonces."""
    password = "ConstantPassword123"
    enc1 = encrypt_memory(sample_memory, password)
    enc2 = encrypt_memory(sample_memory, password)

    assert enc1 != enc2
    # Nonces at header offsets must differ
    # Wrapped DEK nonce: offset 55..67 (12 bytes)
    # Data nonce: offset 115..127 (12 bytes)
    assert enc1[55:67] != enc2[55:67]
    assert enc1[115:127] != enc2[115:127]


def test_dek_fixed_in_session_and_nonces_unique_on_each_save(tmp_path, sample_memory, monkeypatch):
    """
    The DEK is fixed per store and cached in session RAM, while a brand-new
    12-byte nonce is generated on every single save_memory() call.
    """
    mem_file = tmp_path / "memory" / "long_term.json"
    mem_file.parent.mkdir(parents=True)
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)

    password = "DEKPersistenceTestPassword"
    memory_manager.enable_encryption(password)

    # Initial save
    memory_manager.save_memory(sample_memory)
    initial_dek = crypto_store.get_session_dek()
    assert initial_dek is not None
    assert len(initial_dek) == 32

    raw1 = mem_file.read_bytes()
    nonce1 = raw1[115:127]

    # Modify memory and save again
    sample_memory["identity"]["name"]["value"] = "Tony Stark (Mark LV)"
    memory_manager.save_memory(sample_memory)

    assert crypto_store.get_session_dek() == initial_dek  # DEK is FIXED in session!

    raw2 = mem_file.read_bytes()
    nonce2 = raw2[115:127]

    # Nonce must be DIFFERENT on every save!
    assert nonce1 != nonce2

    # Key header (magic, salt, wrapped DEK) remains identical (fast path, zero Scrypt cost)
    assert raw1[:115] == raw2[:115]

    # Data decrypts correctly with the password
    decrypted = memory_manager.load_memory()
    assert decrypted["identity"]["name"]["value"] == "Tony Stark (Mark LV)"


def test_migration_from_unencrypted_to_encrypted_with_backup(tmp_path, sample_memory):
    """
    Migrating an unencrypted JSON memory to encrypted envelope must:
    1. Create a mandatory prior backup.
    2. Write the encrypted file atomically.
    3. Verify decryption before replacing the original.
    """
    import json

    mem_dir = tmp_path / "memory"
    mem_dir.mkdir()
    plain_file = mem_dir / "long_term.json"
    plain_file.write_text(json.dumps(sample_memory), encoding="utf-8")

    password = "MigrationPassword2026!"
    migrate_unencrypted_to_encrypted(
        unencrypted_path=plain_file,
        encrypted_path=plain_file,
        password=password,
    )

    # Backup must exist and contain the unencrypted content
    bak_files = list(mem_dir.glob("*.bak*"))
    assert len(bak_files) >= 1
    assert any("Tony Stark" in b.read_text(encoding="utf-8", errors="ignore") for b in bak_files)

    # plain_file is now encrypted
    data = plain_file.read_bytes()
    assert is_encrypted_memory(data)
    decrypted = decrypt_memory(data, password)
    assert decrypted == sample_memory


def test_memory_manager_load_and_save_encrypted(tmp_path, sample_memory, monkeypatch):
    """
    memory_manager must seamlessly load and save encrypted memory
    when session master password is provided.
    """
    mem_file = tmp_path / "memory" / "long_term.json"
    mem_file.parent.mkdir(parents=True)
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)

    password = "LiveSessionPassword123"
    memory_manager.enable_encryption(password)

    # Save encrypted
    memory_manager.save_memory(sample_memory)
    assert mem_file.exists()
    assert crypto_store.is_encrypted_memory(mem_file)

    # Load encrypted
    loaded = memory_manager.load_memory()
    assert loaded["identity"]["name"]["value"] == "Tony Stark"
    assert not memory_manager.is_degraded_mode()


def test_memory_manager_encrypted_locked_without_password_enters_degraded_mode(tmp_path, sample_memory, monkeypatch):
    """
    When an encrypted memory file is present but no master password is supplied,
    memory_manager must enter DEGRADED MODE (disk writes blocked) without crashing
    and without moving the valid encrypted file to quarantine.
    """
    mem_file = tmp_path / "memory" / "long_term.json"
    mem_file.parent.mkdir(parents=True)
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)

    password = "SecretPasswordToLock"
    enc_bytes = crypto_store.encrypt_memory(sample_memory, password)
    crypto_store.save_atomic_bytes(mem_file, enc_bytes)

    # Ensure no password is set
    crypto_store.clear_session_master_password()
    memory_manager.set_password_provider(None)

    hud_notifications = []
    memory_manager.set_trim_notifier(lambda msg: hud_notifications.append(msg))

    loaded = memory_manager.load_memory()
    # Returns empty memory structure, enters degraded mode
    assert loaded["schema_version"] == 1
    assert memory_manager.is_degraded_mode()
    assert "locked" in memory_manager.get_degraded_reason().lower()

    # The valid encrypted file must NOT have been quarantined or deleted
    assert mem_file.exists()
    assert crypto_store.is_encrypted_memory(mem_file)

    # Attempting to save memory while in degraded mode is blocked from overwriting
    dummy_update = {"identity": {"name": {"value": "Malicious Overwrite", "updated": "2026-10-17"}}}
    memory_manager.save_memory(dummy_update)

    # Original encrypted contents remain intact!
    assert mem_file.read_bytes() == enc_bytes


def test_memory_manager_tampered_encrypted_file_quarantines_and_falls_back_to_bak(tmp_path, sample_memory, monkeypatch):
    """
    Tampered encrypted file with correct password must attempt .bak restore.
    If .bak is unavailable, it is quarantined and system enters degraded mode.
    """
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True)
    mem_file = mem_dir / "long_term.json"
    bak_file = mem_dir / "long_term.json.bak"
    quarantine_dir = tmp_path / "quarantine"
    quarantine_dir.mkdir(parents=True)

    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)
    from core import safe_io
    monkeypatch.setattr(safe_io, "QUARANTINE_DIR", quarantine_dir)

    password = "CorrectPassword_TamperTest"
    crypto_store.set_session_master_password(password)

    # Write valid .bak
    valid_enc_bytes = crypto_store.encrypt_memory(sample_memory, password)
    crypto_store.save_atomic_bytes(bak_file, valid_enc_bytes)

    # Write tampered primary
    tampered_bytes = bytearray(valid_enc_bytes)
    tampered_bytes[-10] ^= 0xFF
    crypto_store.save_atomic_bytes(mem_file, bytes(tampered_bytes))

    hud_msgs = []
    memory_manager.set_trim_notifier(lambda m: hud_msgs.append(m))

    # Should restore from .bak
    loaded = memory_manager.load_memory()
    assert loaded["identity"]["name"]["value"] == "Tony Stark"
    assert not memory_manager.is_degraded_mode()
    assert any("restored from backup" in m.lower() for m in hud_msgs)


def test_memory_manager_change_password_and_backup_export_import(tmp_path, sample_memory, monkeypatch):
    """
    Test end-to-end master password rotation, export, and import of encrypted backups.
    """
    mem_file = tmp_path / "memory" / "long_term.json"
    mem_file.parent.mkdir(parents=True)
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", mem_file)

    pwd1 = "InitialPassword123"
    pwd2 = "UpdatedPassword456"

    # 1. Enable encryption
    memory_manager.enable_encryption(pwd1)
    memory_manager.save_memory(sample_memory)
    assert crypto_store.is_encrypted_memory(mem_file)

    # 2. Change master password
    memory_manager.change_master_password(old_password=pwd1, new_password=pwd2)

    # Should decrypt with pwd2
    crypto_store.set_session_master_password(pwd2)
    loaded = memory_manager.load_memory()
    assert loaded["identity"]["name"]["value"] == "Tony Stark"

    # Should fail with pwd1
    with pytest.raises(crypto_store.DecryptionError):
        crypto_store.decrypt_memory(mem_file.read_bytes(), pwd1)

    # 3. Export encrypted backup
    backup_file = tmp_path / "backups" / "export.enc"
    backup_file.parent.mkdir(parents=True)
    exported_dest = memory_manager.export_encrypted_backup(backup_file, password=pwd2)
    assert exported_dest.exists()
    assert crypto_store.is_encrypted_memory(exported_dest)

    # 4. Import backup into fresh memory location
    new_mem_file = tmp_path / "new_memory" / "long_term.json"
    new_mem_file.parent.mkdir(parents=True)
    monkeypatch.setattr(memory_manager, "MEMORY_PATH", new_mem_file)

    memory_manager.import_encrypted_backup(exported_dest, password=pwd2)
    loaded_new = memory_manager.load_memory()
    assert loaded_new["identity"]["name"]["value"] == "Tony Stark"

