"""
tests/test_viseme_sync_and_interrupt.py — Validação da sincronização concorrente dos visemas
e limpeza visual ao interromper a fala (Etapa 2D.3B).

Testes:
1. Concorrência determinística e multi-thread entre push_visemes e _step (sem corrupção de índice após poda >60 frames).
2. Limpeza atômica e idempotente do schedule via clear_visemes e restauração para nova fala.
3. Fluxo de interrupção em JarvisLive: cancelamento de áudio, limpeza visual e rejeição de updates obsoletos.
"""

import asyncio
import queue
import threading
import time
from unittest.mock import MagicMock, patch
import pytest

from ui import HudCanvas, JarvisUI
from core.headless_ui import HeadlessUI
from main import JarvisLive


def _make_test_hud():
    """Cria uma instância isolada de HudCanvas sem instanciar janelas Qt completas."""
    hud = HudCanvas.__new__(HudCanvas)
    hud._visemes = None
    hud._vis_i = None
    hud._vis_lock = threading.Lock()
    hud._vis_cleared_at = -1.0
    hud._live_amp = 0.0
    hud._amp_disp = 0.0
    hud._step_t = time.time()
    hud._tick = 0
    hud._core_phase = 0.0
    hud._avatar = None
    hud.hud_style = "core"
    hud.speaking = True
    hud.muted = False
    hud.state = "SPEAKING"
    hud._last_t = time.time()
    hud._base_scale = 1.0
    hud._base_halo = 50.0
    hud._scale = 1.0
    hud._halo = 50.0
    hud._blink_tick = 0
    hud._blink = False
    hud._paint_tick = 0
    hud._on_screen = lambda: False
    hud.update = lambda: None
    return hud


# ── TESTE 1: Concorrência entre produtor e consumidor ────────────────────────

def test_deterministic_viseme_pruning_race_prevention():
    """
    Reproduz de forma determinística o cenário da auditoria 2D.3A onde
    played > 60 frames causava decremento de _vis_i antes da atualização de _visemes.
    Com self._vis_lock, a operação é atômica e o consumidor nunca observa estado inconsistente.
    """
    hud = _make_test_hud()

    # Prepara um schedule inicial longo (100 frames) que já foi tocado por mais de 1.5s
    t0_initial = time.time() - 1.5
    hop = 0.02
    initial_frames = [(0.5, 0.4, 0.1)] * 100
    hud._visemes = (list(initial_frames), t0_initial, hop)
    hud._vis_i = 70  # Já consumiu até o frame 70

    # Próximo lote chega com at alinhado
    at_next = t0_initial + 100 * hop
    new_batch = [(0.8, 0.7, 0.2)] * 10

    # Executa push_visemes que ativará 'played > 60'
    hud.push_visemes(new_batch, hop, at_next)

    # Verifica que _visemes e _vis_i foram atualizados de forma coerente
    with hud._vis_lock:
        sched = hud._visemes
        assert sched is not None, "Schedule não deve ser None após push válido"
        frames, t0, h = sched
        # O índice _vis_i deve ser menor ou igual a len(frames)
        assert hud._vis_i is not None
        assert 0 <= hud._vis_i <= len(frames), (
            f"Índice corrompido: _vis_i={hud._vis_i} excede len(frames)={len(frames)}"
        )

    # Executa _step e garante que o consumo não congela nem lança exceção
    hud._step()
    with hud._vis_lock:
        if hud._visemes is not None:
            frames, _, _ = hud._visemes
            if hud._vis_i is not None:
                assert hud._vis_i <= len(frames) + 1


def test_concurrent_producer_consumer_stress():
    """
    Teste de estresse com duas threads concorrentes:
    - Produtor enviando 100 lotes (simulando 200ms de áudio por lote com cursor crescente).
    - Consumidor executando _step a 1000 Hz.
    Verifica que nenhuma exceção é levantada e o índice não é corrompido.
    """
    hud = _make_test_hud()
    errors = []
    stop_event = threading.Event()
    start_time = time.time()
    cursor = [start_time + 0.043]

    def producer():
        try:
            for k in range(80):
                batch = [(0.6, 0.5, 0.0)] * 10
                hud.push_visemes(batch, 0.02, cursor[0])
                cursor[0] += 0.05  # Chegam novos blocos a cada 50ms
                time.sleep(0.002)
        except Exception as e:
            errors.append(f"Producer error: {e}")
        finally:
            stop_event.set()

    def consumer():
        try:
            while not stop_event.is_set():
                hud._step()
                time.sleep(0.001)
        except Exception as e:
            errors.append(f"Consumer error: {e}")

    t1 = threading.Thread(target=producer)
    t2 = threading.Thread(target=consumer)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(errors) == 0, f"Erros durante execução concorrente: {errors}"
    with hud._vis_lock:
        if hud._visemes is not None:
            frames, _, _ = hud._visemes
            if hud._vis_i is not None:
                assert hud._vis_i <= len(frames) + 1


def test_none_vis_i_handling_without_exception():
    """Verifica que quando _vis_i é None, push_visemes não lança TypeError e preserva o schedule."""
    hud = _make_test_hud()
    hud._visemes = ([(0.5, 0.5, 0.0)] * 100, time.time() - 2.0, 0.02)
    hud._vis_i = None  # Consumidor gastou o schedule ou foi reiniciado

    # Próximo bloco deve podar >60 frames sem falhar em `max(0, self._vis_i - played)`
    new_batch = [(0.7, 0.6, 0.1)] * 10
    hud.push_visemes(new_batch, 0.02, time.time() + 0.1)

    with hud._vis_lock:
        assert hud._visemes is not None
        assert hud._vis_i is None or hud._vis_i >= 0


# ── TESTE 2: Limpeza do schedule ─────────────────────────────────────────────

def test_clear_visemes_contract_and_idempotency():
    """Verifica que clear_visemes zera o estado visual, é idempotente e permite nova fala."""
    hud = _make_test_hud()

    # Preenche schedule ativo
    hud.push_visemes([(0.5, 0.5, 0.0)] * 20, 0.02, time.time() + 0.04)
    with hud._vis_lock:
        assert hud._visemes is not None

    # Limpeza
    hud.clear_visemes()
    with hud._vis_lock:
        assert hud._visemes is None
        assert hud._vis_i is None
        assert hud._live_amp == 0.0
        assert hud._vis_cleared_at > 0.0

    # Idempotência: chamadas repetidas não geram erro
    hud.clear_visemes()
    hud.clear_visemes()
    with hud._vis_lock:
        assert hud._visemes is None
        assert hud._vis_i is None

    # Nova fala deve animar normalmente após limpeza
    time.sleep(0.01)
    new_t0 = time.time() + 0.043
    hud.push_visemes([(0.8, 0.7, 0.3)] * 15, 0.02, new_t0)
    with hud._vis_lock:
        assert hud._visemes is not None
        frames, t0, hop = hud._visemes
        assert len(frames) == 15
        assert t0 == new_t0


def test_headless_ui_implements_clear_visemes():
    """Verifica que HeadlessUI implementa clear_visemes sem levantar exceção."""
    ui = HeadlessUI()
    assert hasattr(ui, "clear_visemes")
    ui.clear_visemes()  # No-op sem erro


# ── TESTE 3: Fluxo de interrupção e rejeição de updates obsoletos ─────────────

def _make_mock_live_for_interrupt():
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live._speaking_lock = threading.Lock()
    live._is_speaking = True
    live._current_speaking_text = "JARVIS falando..."
    live.audio_in_queue = queue.Queue()
    live._spk_stream = MagicMock()
    live._visemes = MagicMock()
    live.ui = MagicMock()
    live._turn_done_event = threading.Event()
    live._play_cursor = 123.456
    live._user_speech_active = True
    live._out_latency = 0.05
    live._tail_until = 0.0
    return live


def test_interrupt_triggers_audio_abort_and_visual_clear():
    """Verifica que JarvisLive.interrupt aborta o áudio e limpa os visemas visuais."""
    live = _make_mock_live_for_interrupt()

    # Adiciona dados na fila de áudio
    live.audio_in_queue.put(b"\x00" * 4800)
    live.audio_in_queue.put(b"\x00" * 4800)

    # Executa interrupção
    live.interrupt()

    # Validações obrigatórias
    assert live._interrupted is True, "Flag _interrupted deve ser True"
    assert live._is_speaking is False, "_is_speaking deve ser False"
    assert live.audio_in_queue.empty() is True, "Fila de áudio deve ser esvaziada"
    assert live._spk_stream.abort.called is True, "Stream de som deve ter sido abortado"
    assert live._visemes.reset.called is True, "VisemeStream deve ser reiniciado"
    assert live.ui.clear_visemes.called is True, "UI deve receber clear_visemes()"
    assert live._play_cursor == 0.0, "Cursor de playback deve ser zerado"


def test_stale_update_rejected_after_clear_visemes():
    """
    Verifica que um lote antigo agendado antes da interrupção (com timestamp obsoleto)
    não restaura indevidamente a animação após a limpeza.
    """
    hud = _make_test_hud()

    t_old = time.time()
    hud.push_visemes([(0.5, 0.4, 0.0)] * 10, 0.02, t_old + 0.04)
    with hud._vis_lock:
        assert hud._visemes is not None

    # Simula interrupção no meio da fala
    time.sleep(0.01)
    hud.clear_visemes()
    with hud._vis_lock:
        assert hud._visemes is None

    # Um lote antigo que estava em trânsito no worker thread chega com o timestamp t_old antigo
    hud.push_visemes([(0.5, 0.4, 0.0)] * 10, 0.02, t_old)

    # Deve ser sumariamente rejeitado
    with hud._vis_lock:
        assert hud._visemes is None, "Lote obsoleto não deve restaurar o schedule"

    # Quando a próxima fala legítima chega no futuro, ela é aceita normalmente
    time.sleep(0.01)
    fresh_t = time.time() + 0.043
    hud.push_visemes([(0.9, 0.8, 0.1)] * 10, 0.02, fresh_t)
    with hud._vis_lock:
        assert hud._visemes is not None, "Nova fala válida deve ser aceita"
