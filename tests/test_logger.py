import sys
import threading

from core.logger import (
    setup_logger,
    mask_sensitive,
    handle_sys_exception,
    handle_threading_exception,
    handle_asyncio_exception,
)


def test_mask_sensitive_patterns():
    # Google API key
    key = "AIzaSyD-1234567890abcdef1234567890abcde"
    masked = mask_sensitive(f"Using key {key} for requests")
    assert key not in masked
    assert "AIza[REDACTED]" in masked

    # Bearer token
    bearer = "Bearer ya29.a0AfH6SMA-test_token_12345=="
    masked = mask_sensitive(f"Auth header: {bearer}")
    assert "ya29" not in masked
    assert "Bearer [REDACTED]" in masked

    # token= or token:
    t1 = "token=secret_val_xyz123"
    assert "secret_val_xyz123" not in mask_sensitive(t1)
    assert "token=[REDACTED]" in mask_sensitive(t1)

    t2 = 'token="quoted_secret_val"'
    assert "quoted_secret_val" not in mask_sensitive(t2)
    assert 'token="[REDACTED]"' in mask_sensitive(t2)

    # New Google / Gemini API key format (AQ. prefix, 53 chars)
    new_key = "AQ.AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCdEfGhIjKl"
    masked_new = mask_sensitive(f"Connected using {new_key} in session")
    assert new_key not in masked_new
    assert "AQ.[REDACTED]" in masked_new
    assert "Connected using AQ.[REDACTED] in session" == masked_new

    # key= or api_key:
    k1 = "key=secret_param_value_12345"
    assert "secret_param_value_12345" not in mask_sensitive(k1)
    assert "key=[REDACTED]" in mask_sensitive(k1)

    k2 = 'api_key: "my_api_key_xyz987"'
    assert "my_api_key_xyz987" not in mask_sensitive(k2)
    assert 'api_key: "[REDACTED]"' in mask_sensitive(k2)

    k3 = "gemini_api_key=my_custom_key_456"
    assert "my_custom_key_456" not in mask_sensitive(k3)
    assert "gemini_api_key=[REDACTED]" in mask_sensitive(k3)

    # Legitimate parts of message preserved
    clean_msg = "Error connecting to model gemini-2.0-flash-exp: code 1008 policy_abort (backoff=3s)"
    assert mask_sensitive(clean_msg) == clean_msg
    assert mask_sensitive("") == ""
    assert mask_sensitive(None) == ""

    # pin= or pin:
    p1 = "pin=123456"
    assert "123456" not in mask_sensitive(p1)
    assert "pin=[REDACTED]" in mask_sensitive(p1)

    p2 = 'pin: "9876"'
    assert "9876" not in mask_sensitive(p2)
    assert 'pin: "[REDACTED]"' in mask_sensitive(p2)


def test_logger_file_output_and_secret_redaction(tmp_path):
    log_dir = tmp_path / "logs"
    logger = setup_logger(log_dir=log_dir, install_hooks=False)

    fake_api_key = "AIzaSyDemoSecretKeyForTestingPurposes12"
    assert len(fake_api_key) == 39  # 'AIza' + 35 chars
    fake_new_key = "AQ.TestFakeKeyForGeminiNewFormat1234567890abcdefghijkl"
    assert len(fake_new_key) == 54

    logger.info(f"Connecting to Gemini API with key {fake_api_key} and token=tok_abc12345")
    logger.info(f"Connecting with new key {fake_new_key} and key=secret_key_param")
    logger.warning("Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz and pin=4321")

    # Flush handlers
    for h in logger.handlers:
        h.flush()

    log_file = log_dir / "jarvis.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")

    # Proof that the raw secrets do NOT appear in the log file
    assert fake_api_key not in content
    assert fake_new_key not in content
    assert "secret_key_param" not in content
    assert "tok_abc12345" not in content
    assert "4321" not in content
    assert "AIza[REDACTED]" in content
    assert "AQ.[REDACTED]" in content
    assert "key=[REDACTED]" in content
    assert "token=[REDACTED]" in content
    assert "Bearer [REDACTED]" in content
    assert "pin=[REDACTED]" in content


def test_logger_works_with_none_stdout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    log_dir = tmp_path / "logs"

    # Must not raise when sys.stdout is None (pythonw behavior)
    logger = setup_logger(log_dir=log_dir, install_hooks=False)
    logger.info("Running in pythonw with stdout None")

    for h in logger.handlers:
        h.flush()

    log_file = log_dir / "jarvis.log"
    content = log_file.read_text(encoding="utf-8")
    assert "Running in pythonw with stdout None" in content


def test_rotating_handler_configuration(tmp_path):
    log_dir = tmp_path / "logs"
    logger = setup_logger(log_dir=log_dir, install_hooks=False)

    from logging.handlers import RotatingFileHandler
    rfhs = [h for h in logger.handlers if isinstance(h, RotatingFileHandler)]
    assert len(rfhs) == 1
    rfh = rfhs[0]
    assert rfh.maxBytes == 1_000_000
    assert rfh.backupCount == 5


def test_exception_hooks(tmp_path):
    log_dir = tmp_path / "logs"
    logger = setup_logger(log_dir=log_dir, install_hooks=True)

    # Test sys excepthook
    try:
        raise ValueError("SecretInException: AIzaSyD-1234567890abcdef1234567890abcde")
    except ValueError:
        exc_type, exc_val, exc_tb = sys.exc_info()
        handle_sys_exception(exc_type, exc_val, exc_tb)

    # Test threading excepthook
    try:
        raise RuntimeError("ThreadError token=my_thread_secret")
    except RuntimeError:
        exc_type, exc_val, exc_tb = sys.exc_info()
        args = threading.ExceptHookArgs((exc_type, exc_val, exc_tb, threading.current_thread()))
        handle_threading_exception(args)

    # Test asyncio exception hook
    class DummyLoop:
        pass
    handle_asyncio_exception(DummyLoop(), {"message": "Async error", "exception": Exception("pin=9999")})

    for h in logger.handlers:
        h.flush()

    log_file = log_dir / "jarvis.log"
    content = log_file.read_text(encoding="utf-8")

    assert "AIzaSyD-1234567890abcdef1234567890abcde" not in content
    assert "my_thread_secret" not in content
    assert "9999" not in content
    assert "AIza[REDACTED]" in content
    assert "token=[REDACTED]" in content
    assert "pin=[REDACTED]" in content
