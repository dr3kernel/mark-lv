"""
tests/test_audio_viseme_sync.py — Testes de validação da sincronização labial e latência de áudio (Etapa 2D.4B.1).

Cobre:
A. Ancoragem temporal:
   - Latência simulada de 213,3 ms (PortAudio real no Windows).
   - Latência nula (0.0).
   - Latência inválida (-1.0, None, string).
B. Continuidade dos lotes:
   - 5 lotes consecutivos de ~200 ms (4800 samples a 24 kHz).
   - Chegada em rajada rápida e chegada espaçada.
   - Monotonicidade estrita e ausência de reancoragem espúria.
   - Fusão contínua em HudCanvas sem perda de visemas.
C. Interrupção e recuperação:
   - Reset do cursor em interrupt().
   - Rejeição de frames obsoletos e reancoragem correta no turno seguinte.
D. Pausa longa:
   - Reancoragem correta após silêncio maior que a duração do lote.
"""
from __future__ import annotations

import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from main import JarvisLive, _FIRST_SOUND, _CURSOR_SLACK, RECEIVE_SAMPLE_RATE, _VIS_HOP
from ui import HudCanvas


def _create_mock_live(out_latency=0.213333):
    """Cria uma instância isolada de JarvisLive para testes de áudio/visemas."""
    live = JarvisLive.__new__(JarvisLive)
    live._interrupted = False
    live._speaking_lock = threading.Lock()
    live.audio_in_queue = asyncio.Queue()
    live._turn_done_event = asyncio.Event()
    mock_stream = MagicMock()
    mock_stream.latency = out_latency
    mock_stream.active = True
    mock_stream.stopped = False
    live._spk_stream = mock_stream
    live._open_spk_stream = MagicMock(return_value=mock_stream)
    live._out_latency = out_latency
    live._out_level = 0.0
    live._play_cursor = 0.0
    live._is_speaking = False
    live._current_speaking_text = ""
    live._turn_t0_speech_end = None
    live._turn_t1_transcription = None
    live._turn_t2_ai_response = None
    live._turn_t3_first_audio = None

    live.ui = MagicMock()
    live._visemes = MagicMock()
    # Faz _visemes.frames retornar frames simulados
    live._visemes.frames.side_effect = lambda frames, hop: [(f[0], f[1], f[2]) for f in frames]
    live._echo = MagicMock()
    return live


def _generate_pcm_chunk(samples=4800, freq=440.0):
    """Gera um bloco de PCM 16-bit com tom senoidal para produzir visemas válidos."""
    t = np.linspace(0, samples / RECEIVE_SAMPLE_RATE, samples, endpoint=False)
    waveform = (np.sin(2 * np.pi * freq * t) * 16000).astype(np.int16)
    return waveform.tobytes()


# ── A. Ancoragem temporal ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_first_chunk_temporal_anchoring_real_latency():
    """Valida que o primeiro visema é ancorado exatamente em now + out_latency para 213,3 ms."""
    latency = 0.213333
    live = _create_mock_live(out_latency=latency)

    raw_bytes = _generate_pcm_chunk(samples=4800)
    await live.audio_in_queue.put(raw_bytes)

    pushed_at = []
    def mock_push(frames, hop, at):
        pushed_at.append(at)

    live.ui.push_visemes.side_effect = mock_push

    fixed_now = 1000.0
    with patch("time.time", return_value=fixed_now), \
         patch("asyncio.to_thread", return_value=None):
        # Executa uma única iteração de _play_audio
        task = asyncio.create_task(live._play_audio())
        await asyncio.sleep(0.05)
        live._interrupted = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert len(pushed_at) >= 1
    # Tolerância determinística de 1 ms
    expected_at = fixed_now + latency
    assert abs(pushed_at[0] - expected_at) < 0.001
    assert live._play_cursor > expected_at


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_latency", [0.0, -0.5, None, "invalid"])
async def test_first_chunk_fallback_on_invalid_latency(invalid_latency):
    """Valida fallback seguro para _FIRST_SOUND se _out_latency for 0, negativa ou inválida."""
    live = _create_mock_live(out_latency=invalid_latency)

    raw_bytes = _generate_pcm_chunk(samples=4800)
    await live.audio_in_queue.put(raw_bytes)

    pushed_at = []
    live.ui.push_visemes.side_effect = lambda frames, hop, at: pushed_at.append(at)

    fixed_now = 1000.0
    with patch("time.time", return_value=fixed_now), \
         patch("asyncio.to_thread", return_value=None):
        task = asyncio.create_task(live._play_audio())
        await asyncio.sleep(0.05)
        live._interrupted = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert len(pushed_at) >= 1
    expected_at = fixed_now + _FIRST_SOUND
    assert abs(pushed_at[0] - expected_at) < 0.001


# ── B. Continuidade dos lotes e ausência de reancoragens espúrias ────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("arrival_mode", ["burst", "spaced"])
async def test_consecutive_chunks_continuity_and_no_spurious_reanchors(arrival_mode):
    """
    Simula 5 lotes consecutivos de ~200 ms (4800 amostras a 24 kHz).
    Verifica:
    1. Timestamps 'at' estritamente crescentes e contíguos (at_{k+1} == at_k + batch_duration).
    2. Nenhuma reancoragem espúria por estouro de horizonte.
    3. Fusão contínua no HudCanvas real sem perda de visemas.
    """
    latency = 0.213333
    live = _create_mock_live(out_latency=latency)

    # Cria uma instância real de HudCanvas isolada
    hud = HudCanvas.__new__(HudCanvas)
    hud._visemes = None
    hud._vis_i = None
    hud._vis_lock = threading.Lock()
    hud._vis_cleared_at = -1.0
    live.ui.push_visemes.side_effect = hud.push_visemes

    num_chunks = 5
    batch_samples = 4800
    batch_duration = batch_samples / RECEIVE_SAMPLE_RATE  # 0.200 s

    # Alimenta os 5 blocos na fila
    for _ in range(num_chunks):
        await live.audio_in_queue.put(_generate_pcm_chunk(samples=batch_samples))

    pushed_records = []
    original_push = hud.push_visemes
    def recorded_push(frames, hop, at):
        pushed_records.append((at, len(frames), hop))
        original_push(frames, hop, at)

    hud.push_visemes = recorded_push
    live.ui.push_visemes.side_effect = recorded_push

    sim_time = 1000.0

    async def fake_to_thread(func, *args):
        # Simula o tempo que a escrita consome do buffer
        nonlocal sim_time
        if arrival_mode == "burst":
            sim_time += 0.010  # 10 ms por lote em rajada
        else:
            sim_time += 0.100  # 100 ms por lote espaçado

    def mock_time():
        return sim_time

    with patch("time.time", side_effect=mock_time), \
         patch("asyncio.to_thread", side_effect=fake_to_thread):
        task = asyncio.create_task(live._play_audio())
        # Aguarda todos os lotes serem processados
        while len(pushed_records) < num_chunks:
            await asyncio.sleep(0.01)
        live._interrupted = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert len(pushed_records) == num_chunks

    # 1. Monotonicidade e continuidade estrita
    for k in range(len(pushed_records) - 1):
        at_k = pushed_records[k][0]
        at_next = pushed_records[k + 1][0]
        expected_next = at_k + batch_duration
        assert abs(at_next - expected_next) < 1e-4, (
            f"Lote {k+1} sofreu reancoragem espúria! at={at_next}, esperado={expected_next}"
        )
        assert at_next > at_k, "Quebra de monotonicidade no agendamento!"

    # 2. Verificação de integridade no HudCanvas: todos os frames foram mesclados
    with hud._vis_lock:
        assert hud._visemes is not None
        merged_frames, t0, hop = hud._visemes
        # Cada lote de 4800 samples com _VIS_HOP=480 produz 10 frames de 20 ms
        expected_total_frames = num_chunks * (batch_samples // _VIS_HOP)
        assert len(merged_frames) == expected_total_frames, (
            f"Frames perdidos ou truncados: total={len(merged_frames)}, esperado={expected_total_frames}"
        )


# ── C. Interrupção e recuperação ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_interruption_resets_cursor_and_cleans_schedule():
    """Valida que interrupt() zera o cursor, limpa a agenda e permite novo turno coerente."""
    latency = 0.213333
    live = _create_mock_live(out_latency=latency)

    hud = HudCanvas.__new__(HudCanvas)
    hud._visemes = None
    hud._vis_i = None
    hud._vis_lock = threading.Lock()
    hud._vis_cleared_at = -1.0
    hud.clear_visemes = HudCanvas.clear_visemes.__get__(hud, HudCanvas)
    hud.push_visemes = HudCanvas.push_visemes.__get__(hud, HudCanvas)
    live.ui.hud = hud
    live.ui.clear_visemes = hud.clear_visemes
    live.ui.push_visemes = hud.push_visemes

    # Inicia turno 1 com 1 bloco
    await live.audio_in_queue.put(_generate_pcm_chunk(samples=4800))
    sim_time = 1000.0

    with patch("time.time", side_effect=lambda: sim_time), \
         patch("asyncio.to_thread", return_value=None):
        task1 = asyncio.create_task(live._play_audio())
        await asyncio.sleep(0.05)
        task1.cancel()
        try:
            await task1
        except asyncio.CancelledError:
            pass

    assert live._play_cursor > 0.0

    # Dispara interrupção
    live.interrupt()

    # Confirma reset do cursor e limpeza do HUD
    assert live._play_cursor == 0.0
    with hud._vis_lock:
        assert hud._visemes is None
        assert hud._vis_cleared_at > 0.0

    # Inicia Turno 2 após 1 segundo
    live._interrupted = False
    sim_time = 1002.0
    pushed_t2 = []
    hud.push_visemes = lambda frames, hop, at: pushed_t2.append(at)
    live.ui.push_visemes = hud.push_visemes

    await live.audio_in_queue.put(_generate_pcm_chunk(samples=4800))
    with patch("time.time", side_effect=lambda: sim_time), \
         patch("asyncio.to_thread", return_value=None):
        task2 = asyncio.create_task(live._play_audio())
        await asyncio.sleep(0.05)
        live._interrupted = True
        task2.cancel()
        try:
            await task2
        except asyncio.CancelledError:
            pass

    assert len(pushed_t2) == 1
    # Turno 2 deve ancorar limpo no novo sim_time + latency
    assert abs(pushed_t2[0] - (sim_time + latency)) < 0.001
    assert live._play_cursor > sim_time + latency


# ── D. Pausa longa / Underrun natural ───────────────────────────────────────

@pytest.mark.asyncio
async def test_long_pause_triggers_clean_reanchor():
    """Valida que uma pausa de 1,5s (maior que o lote) reancora para o novo tempo audível."""
    latency = 0.213333
    live = _create_mock_live(out_latency=latency)

    pushed_at = []
    live.ui.push_visemes.side_effect = lambda frames, hop, at: pushed_at.append(at)

    sim_time = 1000.0
    # Bloco 1 no tempo 1000.0
    await live.audio_in_queue.put(_generate_pcm_chunk(samples=4800))

    with patch("time.time", side_effect=lambda: sim_time), \
         patch("asyncio.to_thread", return_value=None):
        task = asyncio.create_task(live._play_audio())
        await asyncio.sleep(0.04)

        # Simula pausa de 1,5s na IA antes de emitir a próxima frase
        sim_time = 1001.5
        await live.audio_in_queue.put(_generate_pcm_chunk(samples=4800))
        await asyncio.sleep(0.04)

        live._interrupted = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert len(pushed_at) == 2
    # Bloco 1 em 1000.0 + latency
    assert abs(pushed_at[0] - (1000.0 + latency)) < 0.001
    # Bloco 2 após a pausa de 1.5s deve ter sido reancorado em 1001.5 + latency
    assert abs(pushed_at[1] - (1001.5 + latency)) < 0.001
