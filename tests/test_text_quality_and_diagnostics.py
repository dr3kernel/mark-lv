"""
tests/test_text_quality_and_diagnostics.py — Tests for pt-BR text revision,
reliable clipboard typing, and process diagnostics telemetry.
"""

import logging
import time
from unittest.mock import MagicMock, patch
import pytest

from core.text_quality import (
    revise_text,
    get_revision_diff,
    detect_language,
    get_install_instructions,
)
from core.diagnostics import log_diagnostics, start_diagnostics_monitor, stop_diagnostics_monitor
from core import task_manager
from actions import computer_control, send_message


# ── Text Quality & Revision Tests ───────────────────────────────────────────

def test_text_quality_accent_corrections():
    """Common missing accents in pt-BR must be reliably corrected while preserving case."""
    raw = "ola voce, como esta? A configuracao padrao do usuario tem duvida na opcao de codigo."
    revised = revise_text(raw)
    assert "olá" in revised
    assert "você" in revised
    assert "configuração" in revised
    assert "padrão" in revised
    assert "usuário" in revised
    assert "dúvida" in revised
    assert "opção" in revised
    assert "código" in revised


def test_text_quality_pt_pt_conversion():
    """European Portuguese vocabulary must be translated to Brazilian Portuguese."""
    raw = "Abra o ficheiro no ecrã para o utilizador iniciar sessão com a palavra-passe."
    revised = revise_text(raw)
    assert "arquivo" in revised
    assert "tela" in revised
    assert "usuário" in revised
    assert "fazer login" in revised
    assert "senha" in revised
    assert "ficheiro" not in revised
    assert "ecrã" not in revised


def test_text_quality_strictly_preserves_urls_paths_code_and_commands():
    """URLs, emails, file paths, shell commands, flags, and code tokens must be untouched."""
    raw = (
        "Envie o relatorio para dev@company.com ou acesse https://github.com/openai/whisper?query=test "
        "e veja C:\\Users\\Administrator\\AppData\\Local\\file.txt . Execute git --version e python_script_run."
    )
    revised = revise_text(raw)
    # URLs, emails, filepaths, and code tokens must not be altered
    assert "https://github.com/openai/whisper?query=test" in revised
    assert "dev@company.com" in revised
    assert "C:\\Users\\Administrator\\AppData\\Local\\file.txt" in revised
    assert "--version" in revised
    assert "python_script_run" in revised


def test_text_quality_never_crashes():
    """Revise text must never raise an exception even on invalid or weird inputs."""
    assert revise_text(None) is None
    assert revise_text("") == ""
    assert revise_text(12345) == 12345
    diff_has, diff_txt = get_revision_diff("voce", "você")
    assert diff_has is True
    assert "você" in diff_txt


def test_language_detection():
    """Verify deterministic language detection for pt-BR, es, en, and fr."""
    assert detect_language("ola voce , como esta ? O ficheiro esta na tela .") == "pt-BR"
    assert detect_language("hola amigo , adios y gracias por su atencion ! Este dia es muy rapido .") == "es"
    assert detect_language("hello , teh meeting is tommorrow and i dont think occured untill now .") == "en"
    assert detect_language("bonjour , ca va ? a bientot pour la reunion tres importante .") == "fr"


def test_text_quality_spanish_corrections():
    """Verify Spanish spelling, accentuation, and punctuation spacing."""
    raw = "hola amigo , adios y gracias por su atencion ! Este dia es muy rapido ."
    revised = revise_text(raw)
    assert "adiós" in revised
    assert "atención" in revised
    assert "día" in revised
    assert "rápido" in revised
    assert "hola amigo," in revised
    assert "atención!" in revised
    assert "rápido." in revised


def test_text_quality_english_corrections():
    """Verify English spelling errors, 'I' capitalization, contractions, and punctuation spacing."""
    raw = "hello , teh meeting is tommorrow and i dont think occured untill now ."
    revised = revise_text(raw)
    assert "the meeting" in revised
    assert "tomorrow" in revised
    assert "I don't think" in revised
    assert "occurred" in revised
    assert "until now." in revised
    assert "hello," in revised


def test_text_quality_french_corrections():
    """Verify French spelling, missing accents, and punctuation spacing."""
    raw = "bonjour , ca va ? a bientot pour la reunion tres importante ."
    revised = revise_text(raw)
    assert "ça va" in revised
    assert "à bientôt" in revised
    assert "réunion" in revised
    assert "très importante." in revised
    assert "bonjour," in revised


def test_text_quality_preserves_tokens_across_languages():
    """Verify URLs, code blocks, commands, and proper names are preserved across all languages."""
    raw_es = "Visite https://google.com y use `docker run -d` con JARVIS o --version ."
    revised_es = revise_text(raw_es, lang="es")
    assert "https://google.com" in revised_es
    assert "`docker run -d`" in revised_es
    assert "JARVIS" in revised_es
    assert "--version" in revised_es

    raw_en = "Check https://github.com/openai and run git --status with Mark-LV on Windows ."
    revised_en = revise_text(raw_en, lang="en")
    assert "https://github.com/openai" in revised_en
    assert "--status" in revised_en
    assert "Mark-LV" in revised_en
    assert "Windows" in revised_en

    raw_fr = "Voir https://siteweb.fr et envoyer a dev@jarvis.ai avec `make build` ."
    revised_fr = revise_text(raw_fr, lang="fr")
    assert "https://siteweb.fr" in revised_fr
    assert "dev@jarvis.ai" in revised_fr
    assert "`make build`" in revised_fr


def test_text_quality_languagetool_integration_and_fallback():
    """Verify LanguageTool is called when available and falls back gracefully when it fails."""
    # 1. Successful LanguageTool call
    mock_lt = MagicMock()
    mock_match = MagicMock()
    mock_match.offset = 0
    mock_match.errorLength = 3
    mock_lt.check.return_value = [mock_match]

    import language_tool_python
    mock_utils = MagicMock()
    mock_utils.correct = MagicMock(return_value="Texto perfeitamente corrigido")
    with patch("core.text_quality._get_languagetool", return_value=mock_lt), \
         patch.object(language_tool_python, "utils", mock_utils):
        res = revise_text("Texto com erro", lang="pt-BR")
        assert res == "Texto perfeitamente corrigido"
        mock_lt.check.assert_called_once()

    # 2. LanguageTool raises exception -> falls back without crashing
    failing_lt = MagicMock()
    failing_lt.check.side_effect = RuntimeError("LanguageTool crash")
    with patch("core.text_quality._get_languagetool", return_value=failing_lt):
        res = revise_text("ola voce", lang="pt-BR")
        assert "olá" in res
        assert "você" in res

    # 3. LanguageTool times out (> 1.0s) -> aborts and falls back to rule-based engine
    def slow_check(text):
        time.sleep(1.2)
        return []

    slow_lt = MagicMock()
    slow_lt.check.side_effect = slow_check
    with patch("core.text_quality._get_languagetool", return_value=slow_lt):
        t0 = time.monotonic()
        res = revise_text("ola voce", lang="pt-BR")
        elapsed = time.monotonic() - t0
        # Timeout boundary respected (~1.0s), fallback applied
        assert elapsed < 1.5
        assert "olá" in res
        assert "você" in res


def test_text_quality_install_instructions():
    """Verify installation instructions are provided."""
    instr = get_install_instructions()
    assert "language_tool_python" in instr
    assert "Java Runtime Environment" in instr
    assert "winget install" in instr


# ── Reliable Typing & Focus Tests ────────────────────────────────────────────

def test_reliable_typing_pastes_and_restores_clipboard():
    """Accented and long text must be pasted via clipboard and restore user's previous clipboard."""
    long_text = "Texto com acentuação e caracteres especiais longo o suficiente para disparar a cópia com segurança."
    with patch.object(computer_control, "_PYPERCLIP", True), \
         patch.object(computer_control, "_PYAUTOGUI", True), \
         patch("actions.computer_control.pyperclip.paste", return_value="PREVIOUS_USER_CLIPBOARD"), \
         patch("actions.computer_control.pyperclip.copy") as mock_copy, \
         patch("actions.computer_control.pyautogui.hotkey") as mock_hotkey, \
         patch("actions.computer_control._has_window_focus", return_value=True):

        res = computer_control._type(long_text)

        assert "reliable paste" in res.lower()
        # Ensure clipboard was copied with revised text AND restored to previous clipboard
        assert mock_copy.call_count >= 2
        calls = [c.args[0] for c in mock_copy.call_args_list]
        assert long_text in calls
        assert "PREVIOUS_USER_CLIPBOARD" in calls[-1]
        assert mock_hotkey.called is True


def test_reliable_typing_aborts_without_focus():
    """Typing must abort safely if no window has foreground focus."""
    with patch("actions.computer_control._has_window_focus", return_value=False), \
         patch("actions.computer_control._PYAUTOGUI", True):
        res = computer_control._type("Texto de teste")
        assert "no active window has focus" in res.lower()


def test_send_message_shows_revised_text_in_confirmation():
    """External send_message confirmation gate must show the revised text."""
    import core.confirm as confirm
    shown_details = []
    confirm.bind(show=lambda t, d: shown_details.append((t, d)), hide=lambda: None)

    res = send_message.send_message({
        "receiver": "Mariana",
        "message_text": "Ola voce pode me enviar o ficheiro hoje ?",
        "platform": "whatsapp",
    })

    assert "[CONFIRMATION_PENDING]" in res
    assert len(shown_details) == 1
    detail_text = shown_details[0][1]
    # Check that accents and pt-BR revisions are shown in confirmation modal
    assert "Olá" in detail_text
    assert "você" in detail_text
    assert "arquivo" in detail_text
    assert "Texto revisado:" in detail_text


# ── Diagnostics Telemetry Tests ──────────────────────────────────────────────

def test_diagnostics_logging_and_warnings(caplog):
    """Diagnostics must record RAM, CPU, open browser pages, stop detector queue, and warn on thresholds."""
    mock_detector = MagicMock()
    mock_detector._queue.qsize.return_value = 8  # Exceeds QUEUE_WARN_THRESHOLD (5)
    mock_detector._total_samples = 32000
    mock_detector.SAMPLE_RATE = 16000

    from core import diagnostics
    diagnostics.set_stop_detector_reference(mock_detector)

    with caplog.at_level(logging.INFO):
        metrics = log_diagnostics(reason="test_check")

    assert metrics["stop_queue_size"] == 8
    assert metrics["stop_buffer_sec"] == 2.0
    assert metrics["ram_mb"] > 0

    # Ensure clean diagnostic log without private content
    diag_logs = [r.message for r in caplog.records if "[DIAGNOSTICS]" in r.message]
    assert len(diag_logs) >= 1
    assert "RAM=" in diag_logs[0]
    assert "BrowserPages=" in diag_logs[0]
    assert "StopQueue=8" in diag_logs[0]

    # Ensure warning triggered on high queue size
    warn_logs = [r.message for r in caplog.records if "[DIAGNOSTICS_WARNING]" in r.message]
    assert len(warn_logs) >= 1
    assert "accumulating" in warn_logs[0]


# ── Multilingual & Unicode Tests ─────────────────────────────────────────────

def test_text_quality_multilingual_and_unicode_preservation():
    """All Unicode characters and punctuation must be strictly preserved across languages."""
    samples = [
        "Atenção, são três ações rápidas, não é coração",
        "¿Cómo estás, niño? ¡Muy bien!",
        "L'œuvre de cet élève est là.",
        "Grüße von der Straße über den Dächern.",
        "こんにちは、世界！日本の技術は素晴らしい。",
        "Olá! 🚀🤖 🎉 ⚠️ © ®",
    ]
    for sample in samples:
        revised = revise_text(sample)
        assert revised == sample, f"Mismatch for sample: {sample} -> {revised}"


def test_reliable_typing_never_uses_pyautogui_typewrite_for_accents():
    """Typing text with accents must never invoke pyautogui.typewrite."""
    accented_text = "Atenção, são três ações rápidas, não é coração"
    with patch.object(computer_control, "pyautogui") as mock_pyautogui, \
         patch.object(computer_control, "_require_pyautogui"), \
         patch.object(computer_control, "_has_window_focus", return_value=True), \
         patch.object(computer_control, "_paste_via_clipboard", return_value=(True, "verified")) as mock_paste:

        res = computer_control._type(accented_text)

        assert mock_pyautogui.typewrite.call_count == 0
        assert mock_paste.called is True
        assert "reliable paste" in res.lower()
        assert "unicode" in res.lower()


def test_real_notepad_unicode_typing():
    """Real test in Windows Notepad verifying that all multilingual characters and emojis are typed intact."""
    import platform
    if platform.system() != "Windows":
        pytest.skip("Notepad test requires Windows")

    import subprocess
    import ctypes
    from ctypes import wintypes
    import pyperclip

    p = subprocess.Popen(["notepad.exe"])
    try:
        time.sleep(1.0)
        EnumWindows = ctypes.windll.user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        notepad_hwnd = None
        def enum_cb(hwnd, lparam):
            nonlocal notepad_hwnd
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
                if any(w in buf.value for w in ["Notepad", "Bloco de Notas", "Sem título"]):
                    notepad_hwnd = hwnd
                    return False
            return True

        EnumWindows(EnumWindowsProc(enum_cb), 0)
        if notepad_hwnd:
            ctypes.windll.user32.ShowWindow(notepad_hwnd, 9)
            ctypes.windll.user32.SetForegroundWindow(notepad_hwnd)
        time.sleep(0.5)

        test_phrase = (
            "Atenção, são três ações rápidas, não é coração. "
            "Español: niño ¿qué? "
            "Français: œuvre élève. "
            "Deutsch: Straße über. "
            "日本語. "
            "Emoji: 🚀🤖"
        )

        res = computer_control._type(test_phrase, verify=False)
        assert "typed" in res.lower()

        # Select all and copy from Notepad to verify content
        VK_CONTROL = 0x11
        ctypes.windll.user32.keybd_event(VK_CONTROL, 0, 0, 0)
        ctypes.windll.user32.keybd_event(0x41, 0, 0, 0)
        ctypes.windll.user32.keybd_event(0x41, 0, 2, 0)
        ctypes.windll.user32.keybd_event(0x43, 0, 0, 0)
        ctypes.windll.user32.keybd_event(0x43, 0, 2, 0)
        ctypes.windll.user32.keybd_event(VK_CONTROL, 0, 2, 0)
        time.sleep(0.3)

        read_back = pyperclip.paste().strip()
        assert read_back == test_phrase
    finally:
        p.terminate()
        try:
            p.wait(timeout=3)
        except Exception:
            pass
