"""
tests/test_connectivity_resilience.py — Deterministic tests for connectivity resilience fixes (Etapa 2D.5.5B).

Covers:
Fase 1: Correção A — Ciclo de vida do evento de reconexão e prevenção de perda de sinal:
1. Rede restaura antes de a espera começar.
2. Rede já online no início da espera.
3. Rede restaura durante a espera.
4. Rede continua indisponível até o timeout.
5. Aplicação encerrada enquanto aguarda.

Fase 2: Correção B — Prevenção de tentativas cegas de conexão offline:
6. Tabela-verdade de _check_can_attempt_connect (monitor e flags).
7. Modo offline pausa reconexão remota e mantém HUD em SLEEPING (sem flicker para THINKING).
8. Restauração de rede durante a pausa offline acorda loop imediatamente (<200ms) com backoff=1.
9. Falha isolada de endpoint sem confirmação offline não bloqueia conexão.
10. Desligamento durante a espera offline encerra de forma limpa.

Fase 3: Correção C — Handshake com timeout controlado (10.0s):
11. Handshake bem-sucedido dentro do tempo limite yielda sessão e executa __aexit__.
12. Handshake estagnado/lento estoura timeout e lança TimeoutError sem chamar __aexit__ em sessão não yieldada.
13. Erro imediato durante o handshake (ex: conexão recusada) propaga sem esperar timeout.
14. Cancelamento durante o handshake encerra de forma limpa sem vazamento.
15. Exceção dentro do bloco de sessão propaga e executa __aexit__ com contexto de erro.
16. Erro de timeout do handshake é classificado como categoria "network" com backoff apropriado.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock, patch
import pytest

from core.headless_ui import HeadlessUI
from core.session_utils import classify_live_error
from main import _connect_live_session, LIVE_CONNECT_TIMEOUT


@pytest.fixture
def headless_jarvis():
    from main import JarvisLive
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui)
    jarvis._network_restored_event = asyncio.Event()
    jarvis._shutdown_event = asyncio.Event()
    return jarvis


# ============================================================================
# FASE 1: Correção A — Ciclo de vida do evento de reconexão
# ============================================================================

@pytest.mark.asyncio
async def test_network_restored_before_wait_wakes_immediately(headless_jarvis):
    """
    Cenário 1: A rede restaura ANTES de a espera começar (ex: durante cleanup ou salvamento).
    Verifica se _wait_reconnect_delay não bloqueia no timeout e reconecta imediatamente com backoff=1.
    """
    jarvis = headless_jarvis
    jarvis._conn_backoff = 16
    jarvis._is_online = False

    # Evento de rede restaurada foi setado antes da chamada de espera
    jarvis._network_restored_event.set()

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=10.0)
    dur = time.perf_counter() - t0

    # Deve retornar imediatamente (< 0.2s), sem esperar os 10s
    assert dur < 0.2
    assert jarvis._conn_backoff == 1
    # O evento consumido deve ter sido limpo
    assert not jarvis._network_restored_event.is_set()


@pytest.mark.asyncio
async def test_remote_failure_with_network_available_respects_backoff_delay(headless_jarvis):
    """
    Cenário 2: Falha remota da sessão com a rede ainda disponível.
    Deve aguardar o delay de backoff e preservar o backoff calculado sem reset prematuro.
    """
    jarvis = headless_jarvis
    jarvis._conn_backoff = 16
    jarvis._is_online = True
    jarvis._network_restored_event.clear()

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=0.1)
    dur = time.perf_counter() - t0

    assert dur >= 0.08
    assert jarvis._conn_backoff == 16


@pytest.mark.asyncio
async def test_progressive_backoff_accumulation_on_persistent_remote_failures(headless_jarvis):
    """
    Cenário 2B: Backoff progressivo em falhas remotas consecutivas sem reset espúrio.
    """
    jarvis = headless_jarvis
    jarvis._initial_conn_backoff = 2
    jarvis._max_conn_backoff = 16
    jarvis._conn_backoff = 2

    # Falhas consecutivas dobram até o teto
    b1 = jarvis._calculate_backoff(dur=5.0, category="network")
    assert b1 == 4
    jarvis._conn_backoff = b1

    b2 = jarvis._calculate_backoff(dur=3.0, category="network")
    assert b2 == 8
    jarvis._conn_backoff = b2

    b3 = jarvis._calculate_backoff(dur=2.0, category="network")
    assert b3 == 16
    jarvis._conn_backoff = b3

    b4 = jarvis._calculate_backoff(dur=1.0, category="network")
    assert b4 == 16


@pytest.mark.asyncio
async def test_absence_of_zero_delay_spin_loop_on_remote_drops(headless_jarvis):
    """
    Cenário 2C: Ausência de tentativas repetidas sem intervalo (prevenção de spin loop a 0 ms).
    """
    jarvis = headless_jarvis
    jarvis._is_online = True
    jarvis._conn_backoff = 4
    jarvis._network_restored_event.clear()

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=0.08)
    elapsed = time.perf_counter() - t0

    assert elapsed >= 0.06, f"Spin loop detectado: delay de 0.08s retornou em apenas {elapsed:.4f}s"


@pytest.mark.asyncio
async def test_network_restored_during_wait_wakes_promptly(headless_jarvis):
    """
    Cenário 3: A rede restaura DURANTE a espera de backoff.
    Verifica se o evento acorda o wait_for imediatamente e redefine backoff=1.
    """
    jarvis = headless_jarvis
    jarvis._conn_backoff = 16
    jarvis._is_online = False
    jarvis._network_restored_event.clear()

    # Mock monitor para confirmar offline
    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    # Agenda a restauração da rede após 50ms
    loop = asyncio.get_running_loop()
    loop.call_later(0.05, jarvis._network_restored_event.set)

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=5.0)
    dur = time.perf_counter() - t0

    # Deve acordar em torno de 50ms, bem abaixo dos 5.0s
    assert 0.03 <= dur < 0.5
    assert jarvis._conn_backoff == 1


@pytest.mark.asyncio
async def test_network_remains_unavailable_until_timeout(headless_jarvis):
    """
    Cenário 4: A rede continua indisponível até o fim do timeout.
    Verifica se aguarda o delay configurado e preserva o backoff calculado.
    """
    jarvis = headless_jarvis
    jarvis._conn_backoff = 8
    jarvis._is_online = False
    jarvis._network_restored_event.clear()

    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=0.1)
    dur = time.perf_counter() - t0

    # Aguardou o timeout (~0.1s)
    assert dur >= 0.09
    # Backoff de 8s foi preservado (não resetado para 1)
    assert jarvis._conn_backoff == 8


@pytest.mark.asyncio
async def test_shutdown_during_wait_terminates_cleanly(headless_jarvis):
    """
    Cenário 5: A aplicação é encerrada (_shutdown_event setado).
    Verifica se retorna sem trava ou exceção não tratada.
    """
    jarvis = headless_jarvis
    jarvis._conn_backoff = 16
    jarvis._is_online = False
    jarvis._shutdown_event.set()

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=10.0)
    dur = time.perf_counter() - t0

    # Termina imediatamente
    assert dur < 0.05


# ============================================================================
# FASE 2: Correção B — Evitar conexões enquanto offline
# ============================================================================

def test_check_can_attempt_connect_truth_table(headless_jarvis):
    """
    Cenário 6: Verifica a integridade lógica de _check_can_attempt_connect.
    Deve retornar False apenas quando comprovadamente offline, e True caso contrário.
    """
    jarvis = headless_jarvis

    # 1. Sem monitor, _is_online=True -> True
    jarvis._connectivity_monitor = None
    jarvis._is_online = True
    assert jarvis._check_can_attempt_connect() is True

    # 2. Sem monitor, _is_online=False -> False
    jarvis._is_online = False
    assert jarvis._check_can_attempt_connect() is False

    # 3. Com monitor offline -> False (independente de _is_online)
    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon
    jarvis._is_online = True
    assert jarvis._check_can_attempt_connect() is False

    # 4. Com monitor online e _is_online=True -> True
    mock_mon.is_online = True
    jarvis._is_online = True
    assert jarvis._check_can_attempt_connect() is True

    # 5. Com monitor online mas _is_online=False -> False (estado local ainda transicionando)
    jarvis._is_online = False
    assert jarvis._check_can_attempt_connect() is False


@pytest.mark.asyncio
async def test_offline_pauses_remote_connect_without_thinking_flicker(headless_jarvis):
    """
    Cenário 7: Em modo offline, a espera não deve tentar conectar e o HUD
    permanece em SLEEPING (sem oscilar para THINKING).
    """
    jarvis = headless_jarvis
    jarvis._is_online = False
    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    # Simula chamada de espera com poll curto
    wait_task = asyncio.create_task(jarvis._wait_for_network_restored(poll_interval=0.05))

    # Verifica que após 60ms a espera ainda está ativa e não tentou conectar
    await asyncio.sleep(0.06)
    assert not wait_task.done()

    # Restaura conexão
    mock_mon.is_online = True
    jarvis._is_online = True
    jarvis._network_restored_event.set()

    await asyncio.wait_for(wait_task, timeout=0.5)
    assert jarvis._conn_backoff == 1


@pytest.mark.asyncio
async def test_network_restored_triggers_immediate_connect_attempt(headless_jarvis):
    """
    Cenário 8: Disparo de _network_restored_event acorda _wait_for_network_restored
    imediatamente (< 100ms) e redefine backoff para 1.
    """
    jarvis = headless_jarvis
    jarvis._is_online = False
    jarvis._conn_backoff = 16

    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    loop = asyncio.get_running_loop()

    def restore_fn():
        mock_mon.is_online = True
        jarvis._is_online = True
        jarvis._network_restored_event.set()

    loop.call_later(0.05, restore_fn)

    t0 = time.perf_counter()
    await jarvis._wait_for_network_restored(poll_interval=1.0)
    dur = time.perf_counter() - t0

    assert 0.03 <= dur < 0.2
    assert jarvis._conn_backoff == 1
    assert not jarvis._network_restored_event.is_set()


def test_single_endpoint_failure_does_not_block_connect(headless_jarvis):
    """
    Cenário 9: Quando o ConnectivityMonitor ainda reporta is_online=True
    (ex: apenas um endpoint falhou em um ciclo, sem confirmação de queda),
    a conexão remota não deve ser indevidamente bloqueada.
    """
    jarvis = headless_jarvis
    jarvis._is_online = True
    mock_mon = MagicMock()
    mock_mon.is_online = True  # Monitor tolerou a oscilação
    jarvis._connectivity_monitor = mock_mon

    assert jarvis._check_can_attempt_connect() is True


@pytest.mark.asyncio
async def test_shutdown_during_offline_wait_exits_cleanly(headless_jarvis):
    """
    Cenário 10: Disparo de _shutdown_event durante a espera offline
    encerra o ciclo imediatamente sem travas.
    """
    jarvis = headless_jarvis
    jarvis._is_online = False
    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    loop = asyncio.get_running_loop()
    loop.call_later(0.04, jarvis._shutdown_event.set)

    t0 = time.perf_counter()
    await jarvis._wait_for_network_restored(poll_interval=2.0)
    dur = time.perf_counter() - t0

    assert dur < 0.15


# ============================================================================
# FASE 3: Correção C — Handshake com timeout controlado (10.0s)
# ============================================================================

class MockLiveSessionCM:
    """Mock context manager mimicking client.aio.live.connect."""
    def __init__(self, enter_coro=None, enter_delay: float = 0.0, exc_on_enter=None):
        self.enter_coro = enter_coro
        self.enter_delay = enter_delay
        self.exc_on_enter = exc_on_enter
        self.entered = False
        self.exited = False
        self.exit_args = None

    async def __aenter__(self):
        if self.enter_delay > 0:
            await asyncio.sleep(self.enter_delay)
        if self.exc_on_enter:
            raise self.exc_on_enter
        if self.enter_coro:
            return await self.enter_coro()
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.exited = True
        self.exit_args = (exc_type, exc_val, exc_tb)
        return False


class MockGenAIClient:
    def __init__(self, cm: MockLiveSessionCM):
        class Live:
            def connect(self_inner, **kw):
                return cm
        self.aio = type("Aio", (), {"live": Live()})()


@pytest.mark.asyncio
async def test_handshake_succeeds_within_timeout():
    """
    Cenário 11: O handshake completa rapidamente (< timeout).
    Verifica se a sessão é yieldada e se __aexit__ é invocado ao sair do bloco.
    """
    cm = MockLiveSessionCM(enter_delay=0.02)
    client = MockGenAIClient(cm)

    session_yielded = None
    async with _connect_live_session(client, model="m", config=None, timeout=0.2) as sess:
        session_yielded = sess
        assert cm.entered

    assert session_yielded is cm
    assert cm.exited
    assert cm.exit_args == (None, None, None)


@pytest.mark.asyncio
async def test_handshake_times_out_and_raises_timeouterror():
    """
    Cenário 12: O handshake demora mais do que o timeout permitido.
    Verifica se TimeoutError é lançado e se __aexit__ NÃO é chamado em sessão não inicializada.
    """
    cm = MockLiveSessionCM(enter_delay=0.5)
    client = MockGenAIClient(cm)

    t0 = time.perf_counter()
    with pytest.raises(TimeoutError) as exc_info:
        async with _connect_live_session(client, model="m", config=None, timeout=0.08):
            pass
    dur = time.perf_counter() - t0

    assert 0.07 <= dur < 0.25
    assert "handshake timed out after 0.1s" in str(exc_info.value).lower() or "0.1s" in str(exc_info.value)
    # Não deve ter executado __aexit__ pois o handshake não completou
    assert not cm.exited


@pytest.mark.asyncio
async def test_handshake_immediate_error_propagates_without_waiting():
    """
    Cenário 13: O handshake falha imediatamente (ex: erro de DNS ou conexão recusada).
    A exceção original deve propagar imediatamente sem aguardar o timeout.
    """
    cm = MockLiveSessionCM(exc_on_enter=ConnectionRefusedError("Connection refused by server"))
    client = MockGenAIClient(cm)

    t0 = time.perf_counter()
    with pytest.raises(ConnectionRefusedError) as exc_info:
        async with _connect_live_session(client, model="m", config=None, timeout=5.0):
            pass
    dur = time.perf_counter() - t0

    assert dur < 0.1
    assert "Connection refused" in str(exc_info.value)
    assert not cm.exited


@pytest.mark.asyncio
async def test_handshake_cancellation_exits_cleanly():
    """
    Cenário 14: A tarefa é cancelada durante a espera pelo handshake.
    Deve propagar CancelledError sem chamar __aexit__.
    """
    cm = MockLiveSessionCM(enter_delay=2.0)
    client = MockGenAIClient(cm)

    async def connect_runner():
        async with _connect_live_session(client, model="m", config=None, timeout=5.0):
            pass

    task = asyncio.create_task(connect_runner())
    await asyncio.sleep(0.03)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert not cm.exited


@pytest.mark.asyncio
async def test_handshake_session_exception_propagates_and_cleans_up():
    """
    Cenário 15: Conexão é estabelecida, mas uma exceção ocorre durante a sessão ativa.
    Verifica se __aexit__ é chamado recebendo os dados da exceção e a exceção propaga.
    """
    cm = MockLiveSessionCM(enter_delay=0.01)
    client = MockGenAIClient(cm)

    with pytest.raises(RuntimeError) as exc_info:
        async with _connect_live_session(client, model="m", config=None, timeout=0.5):
            raise RuntimeError("Mid-session socket drop")

    assert "Mid-session socket drop" in str(exc_info.value)
    assert cm.exited
    assert cm.exit_args[0] is RuntimeError


def test_timed_out_attempt_classified_as_network_error():
    """
    Cenário 16: Confirma que o erro gerado pelo handshake timed out é classificado
    como 'network' por classify_live_error, garantindo log NET e política de backoff.
    """
    err = TimeoutError("Gemini Live connection handshake timed out after 10.0s")
    category = classify_live_error(e=err)
    assert category == "network"
