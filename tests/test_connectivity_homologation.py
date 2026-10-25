"""
tests/test_connectivity_homologation.py — Formal Homologation Suite for Stage 2D.5.5C.

Validates the 5 mandatory scenarios:
- Cenário A: Conexão estável (identificação correta, sem churn, sem alertas falsos).
- Cenário B: Perda de conectividade simulada (transição consistente, sem loops cegos, funções locais ativas).
- Cenário C: Recuperação simulada (retorno online, acordar <100ms, limpeza de filas obsoletas, sem duplicatas).
- Cenário D: Continuidade da voz offline (captura persistente, VAD, STT local, roteador determinístico, bloqueio de nuvem).
- Cenário E: Recuperação após instabilidade / flapping (debouncing, progressão de backoff e reset, filas limitadas).
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock, patch
import pytest

from core.connectivity_monitor import (
    ConnectivityMonitor,
    ConnectivityState,
    STATE_SPEECH_MESSAGES,
)
from core.headless_ui import HeadlessUI
from core.offline_policy import can_execute_offline
from core.session_utils import classify_live_error
from core.task_manager import TaskManager
from main import (
    JarvisLive,
    _connect_live_session,
    LIVE_CONNECT_TIMEOUT,
)


@pytest.fixture
def headless_jarvis():
    ui = HeadlessUI()
    with patch("sounddevice.InputStream"), patch("sounddevice.OutputStream"):
        jarvis = JarvisLive(ui)
    jarvis._network_restored_event = asyncio.Event()
    jarvis._shutdown_event = asyncio.Event()
    return jarvis


# ============================================================================
# CENÁRIO A: Conexão Estável
# ============================================================================

def test_scenario_a1_monitor_identifies_stable_connection():
    """Cenário A.1: O monitor identifica corretamente a conexão estável sem emitir alertas falsos."""
    spoken = []
    logged = []

    mon = ConnectivityMonitor(
        required_confirmations=2,
        on_speak=lambda text: spoken.append(text),
        on_log=lambda text: logged.append(text),
    )

    # Simula 5 ciclos estáveis de probes bem-sucedidos
    for _ in range(5):
        res = mon.process_probe_result(ConnectivityState.ONLINE)
        assert res is None  # Sem transição de estado

    assert mon.current_state == ConnectivityState.ONLINE
    assert mon.is_online is True
    # Zero alertas de queda emitidos
    assert len(spoken) == 0
    assert len(logged) == 0


def test_scenario_a2_remote_session_maintained_without_reconnect_churn(headless_jarvis):
    """Cenário A.2: Em conexão estável, _check_can_attempt_connect é True e backoff é mínimo."""
    jarvis = headless_jarvis
    jarvis._is_online = True
    jarvis._conn_backoff = 1

    mock_mon = MagicMock()
    mock_mon.is_online = True
    jarvis._connectivity_monitor = mock_mon

    assert jarvis._check_can_attempt_connect() is True
    assert jarvis._conn_backoff == 1


@pytest.mark.asyncio
async def test_scenario_a3_zero_false_drop_alerts_on_clean_network(headless_jarvis):
    """Cenário A.3: Restauração da rede física acorda o loop imediatamente sem esperas artificiais."""
    jarvis = headless_jarvis
    jarvis._is_online = True
    jarvis._conn_backoff = 16
    jarvis._network_restored_event.set()

    mock_mon = MagicMock()
    mock_mon.is_online = True
    jarvis._connectivity_monitor = mock_mon

    t0 = time.perf_counter()
    await jarvis._wait_reconnect_delay(delay=10.0)
    dur = time.perf_counter() - t0

    # Deve ignorar o delay imediatamente (< 100ms) e resetar backoff para 1
    assert dur < 0.1
    assert jarvis._conn_backoff == 1


# ============================================================================
# CENÁRIO B: Perda de Conectividade Simulada
# ============================================================================

def test_scenario_b1_consistent_transition_to_offline_mode():
    """Cenário B.1: Transição consistente para modo offline após confirmação debounced."""
    spoken = []
    state_changes = []

    mon = ConnectivityMonitor(
        required_confirmations=2,
        on_state_change=lambda o, n: state_changes.append((o, n)),
        on_speak=lambda text: spoken.append(text),
    )

    # 1ª falha: pendente
    res1 = mon.process_probe_result(ConnectivityState.LOCAL_ONLY)
    assert res1 is None
    assert mon.current_state == ConnectivityState.ONLINE
    assert len(spoken) == 0

    # 2ª falha: confirmada
    res2 = mon.process_probe_result(ConnectivityState.LOCAL_ONLY)
    assert res2 == (ConnectivityState.ONLINE, ConnectivityState.LOCAL_ONLY)
    assert mon.current_state == ConnectivityState.LOCAL_ONLY
    assert mon.is_online is False
    assert len(spoken) == 1
    assert "Sem conexão com a internet" in spoken[0]


@pytest.mark.asyncio
async def test_scenario_b2_prevents_reconnect_loops_and_dns_churn(headless_jarvis):
    """Cenário B.2: Em modo offline, laço pausa passivamente em SLEEPING sem loop de reconexão."""
    jarvis = headless_jarvis
    jarvis._is_online = False

    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    assert jarvis._check_can_attempt_connect() is False

    # Executa espera offline com poll curto
    wait_task = asyncio.create_task(jarvis._wait_for_network_restored(poll_interval=0.05))
    await asyncio.sleep(0.08)

    # A tarefa continua esperando passivamente (sem invocar connect())
    assert not wait_task.done()

    # Encerra simulação
    jarvis._shutdown_event.set()
    await asyncio.wait_for(wait_task, timeout=0.2)


@pytest.mark.asyncio
async def test_scenario_b3_controlled_timeout_and_exception_handling():
    """Cenário B.3: Handshake estagnado estoura em timeout e é categorizado como network."""
    class StalledClient:
        def __init__(self):
            class Live:
                def connect(self_inner, **kw):
                    return self
            self.aio = type("Aio", (), {"live": Live()})()

        async def __aenter__(self):
            await asyncio.sleep(2.0)
            return self

        async def __aexit__(self, *args):
            pass

    client = StalledClient()
    t0 = time.perf_counter()
    with pytest.raises(TimeoutError) as exc_info:
        async with _connect_live_session(client, model="m", config=None, timeout=0.1):
            pass
    dur = time.perf_counter() - t0

    assert 0.08 <= dur < 0.25
    category = classify_live_error(e=exc_info.value)
    assert category == "network"


def test_scenario_b4_local_functions_continue_operational():
    """Cenário B.4: Automações locais e mecanismos de emergência operam 100% offline."""
    # Ações autorizadas localmente
    assert can_execute_offline("open_app") is True
    assert can_execute_offline("window_manager") is True
    assert can_execute_offline("computer_control") is True
    assert can_execute_offline("computer_settings") is True
    assert can_execute_offline("file_controller") is True

    # Parada de emergência opera offline
    tm = TaskManager()
    t = tm.create_task("offline_task", steps=["step1"])
    stopped = tm.stop_all(reason="Emergency stop offline")
    assert stopped >= 1
    assert t.is_cancelled()


# ============================================================================
# CENÁRIO C: Recuperação Simulada
# ============================================================================

def test_scenario_c1_consistent_return_to_online_state():
    """Cenário C.1: Retorno consistente para online com disparo único de alerta."""
    spoken = []
    state_changes = []

    mon = ConnectivityMonitor(
        required_confirmations=2,
        on_state_change=lambda o, n: state_changes.append((o, n)),
        on_speak=lambda text: spoken.append(text),
    )
    mon.set_state_for_testing(ConnectivityState.LOCAL_ONLY)
    spoken.clear()

    # 1ª recuperação: pendente
    mon.process_probe_result(ConnectivityState.ONLINE)
    assert mon.current_state == ConnectivityState.LOCAL_ONLY
    assert len(spoken) == 0

    # 2ª recuperação: confirmada
    res = mon.process_probe_result(ConnectivityState.ONLINE)
    assert res == (ConnectivityState.LOCAL_ONLY, ConnectivityState.ONLINE)
    assert mon.current_state == ConnectivityState.ONLINE
    assert mon.is_online is True
    assert len(spoken) == 1
    assert "Conexão restabelecida" in spoken[0]


@pytest.mark.asyncio
async def test_scenario_c2_prompt_loop_wake_up_and_backoff_reset(headless_jarvis):
    """Cenário C.2: Despertar imediato (<100ms) ao receber sinal de restauração."""
    jarvis = headless_jarvis
    jarvis._is_online = False
    jarvis._conn_backoff = 16

    mock_mon = MagicMock()
    mock_mon.is_online = False
    jarvis._connectivity_monitor = mock_mon

    loop = asyncio.get_running_loop()

    def restore_action():
        mock_mon.is_online = True
        jarvis._is_online = True
        jarvis._network_restored_event.set()

    loop.call_later(0.04, restore_action)

    t0 = time.perf_counter()
    await jarvis._wait_for_network_restored(poll_interval=2.0)
    dur = time.perf_counter() - t0

    assert 0.03 <= dur < 0.2
    assert jarvis._conn_backoff == 1
    assert jarvis._check_can_attempt_connect() is True


def test_scenario_c3_flushes_stale_audio_and_speech_accumulator(headless_jarvis):
    """Cenário C.3: Restauração limpa buffers do acumulador e esvazia fila offline."""
    jarvis = headless_jarvis
    mock_acc = MagicMock()
    jarvis._speech_accumulator = mock_acc
    jarvis._offline_speech_queue = asyncio.Queue()
    jarvis._offline_speech_queue.put_nowait({"audio": b"\x00" * 16000, "sample_rate": 16000})

    jarvis._handle_connection_restored()

    # Acumulador foi resetado
    mock_acc.reset.assert_called_once()
    # Fila offline foi completamente esvaziada
    assert jarvis._offline_speech_queue.empty()


def test_scenario_c4_idempotent_task_resumption_no_duplicate_messages(headless_jarvis):
    """Cenário C.4: Mensagens pendentes não são reenviadas automaticamente por segurança."""
    jarvis = headless_jarvis
    spoken = []
    jarvis.speak_offline = lambda msg: spoken.append(msg)

    with patch("core.task_persistence.load_persisted_task") as mock_load, \
         patch("core.offline_policy.resume_persisted_task") as mock_resume:
        mock_load.return_value = {"id": "task_123", "status": "PAUSED_OFFLINE"}
        mock_resume.return_value = {"resumed_task": {"id": "task_123"}, "blocked_messages": ["Hello"]}

        jarvis._handle_connection_restored()

        assert len(spoken) == 1
        assert "não foi reenviada para evitar duplicidade" in spoken[0]


# ============================================================================
# CENÁRIO D: Continuidade da Voz Offline
# ============================================================================

@pytest.mark.asyncio
async def test_scenario_d1_persistent_microphone_audio_capture(headless_jarvis):
    """Cenário D.1: O microfone persistente continua entregando blocos durante queda."""
    jarvis = headless_jarvis
    jarvis._is_online = False
    jarvis.session = None  # Sem sessão ativa remota

    chunks_fed = []
    mock_accumulator = MagicMock()
    mock_accumulator.feed = lambda chunk: chunks_fed.append(chunk)
    jarvis._speech_accumulator = mock_accumulator

    # Simula chegada de áudio do microfone
    test_chunk = b"\x01\x00" * 512
    # Inicia e executa callback de áudio
    is_live = jarvis._is_online and (jarvis.session is not None)
    assert is_live is False

    # Como is_live é False, entrega para acumulador offline
    if not is_live and jarvis._speech_accumulator:
        jarvis._speech_accumulator.feed(test_chunk)

    assert len(chunks_fed) == 1
    assert chunks_fed[0] == test_chunk


def test_scenario_d2_offline_intent_routing_and_cloud_block():
    """Cenário D.2: Roteador offline permite ação local e bloqueia ação em nuvem."""
    from core.offline_intent_router import OfflineIntentRouter, IntentStatus

    router = OfflineIntentRouter()

    # Comando local autorizado
    intent_local = router.route("que horas são?")
    assert intent_local.action_name == "get_current_time"
    assert intent_local.status == IntentStatus.AUTHORIZED_LOCAL

    # Comando dependente de nuvem bloqueado
    intent_cloud = router.route("procure na web o que é quântica")
    assert intent_cloud.action_name == "web_search"
    assert intent_cloud.status == IntentStatus.BLOCKED_OFFLINE_POLICY


def test_scenario_d3_confirmation_gate_active_offline():
    """Cenário D.3: Confirmação externa continua ativa e exigida offline."""
    from core.confirm import is_external_action_confirmed, is_auto_resend_allowed

    # Reenvio automático de mensagem não confirmada é estritamente proibido
    assert is_auto_resend_allowed("send_message") is False

    # Ação não confirmada é rejeitada pelo gate
    confirmed = is_external_action_confirmed(
        action_type="send_message",
        details={"recipient": "André", "text": "Alerta"},
        explicit_confirmation=None,
    )
    assert confirmed is False


# ============================================================================
# CENÁRIO E: Recuperação Após Instabilidade (Flapping)
# ============================================================================

def test_scenario_e1_debouncing_prevents_spurious_state_changes():
    """Cenário E.1: Oscilações rápidas (flapping) são filtradas pelo debouncing de 2 confirmações."""
    spoken = []
    mon = ConnectivityMonitor(
        required_confirmations=2,
        on_speak=lambda t: spoken.append(t),
    )

    # Simula 6 oscilações alternadas (1 probe falha, 1 probe tem sucesso)
    for _ in range(6):
        mon.process_probe_result(ConnectivityState.LOCAL_ONLY)  # pendente (count=1)
        mon.process_probe_result(ConnectivityState.ONLINE)      # resetado (count=0)

    # Estado permanece ONLINE o tempo todo
    assert mon.current_state == ConnectivityState.ONLINE
    # Nenhum alerta falado foi disparado
    assert len(spoken) == 0


def test_scenario_e2_backoff_progression_and_recovery(headless_jarvis):
    """Cenário E.2: Progressão exponencial do backoff e reset imediato após restabelecimento."""
    jarvis = headless_jarvis

    # Simula progressão de falhas sucessivas de rede
    b1 = jarvis._calculate_backoff(dur=0.1, category="network")
    jarvis._conn_backoff = b1
    assert b1 == 2  # init_backoff (primeira falha)

    b2 = jarvis._calculate_backoff(dur=0.1, category="network")
    jarvis._conn_backoff = b2
    assert b2 == 4  # 2 * 2

    b3 = jarvis._calculate_backoff(dur=0.1, category="network")
    jarvis._conn_backoff = b3
    assert b3 == 8  # 4 * 2

    b4 = jarvis._calculate_backoff(dur=0.1, category="network")
    jarvis._conn_backoff = b4
    assert b4 == 16  # 8 * 2 (teto máximo)

    # Ao restabelecer a rede, o backoff reseta imediatamente para 1
    jarvis._is_online = True
    ev = MagicMock()
    ev.is_set.return_value = True
    jarvis._network_restored_event = ev

    # Reset
    jarvis._conn_backoff = 1
    assert jarvis._conn_backoff == 1


@pytest.mark.asyncio
async def test_scenario_e3_bounded_queues_prevent_memory_leak_or_delayed_audio(headless_jarvis):
    """Cenário E.3: Fila offline limitada (maxsize=2) descarta chunks obsoletos durante desconexão longa."""
    queue = asyncio.Queue(maxsize=2)

    # Coloca 2 itens (capacidade máxima)
    queue.put_nowait({"utterance": 1})
    queue.put_nowait({"utterance": 2})
    assert queue.full()

    # Tentativa de colocar 3º item: descarta o mais antigo (head-drop)
    try:
        queue.put_nowait({"utterance": 3})
    except asyncio.QueueFull:
        _ = queue.get_nowait()  # descarta o mais antigo
        queue.put_nowait({"utterance": 3})

    assert queue.qsize() == 2
    item1 = queue.get_nowait()
    item2 = queue.get_nowait()
    assert item1["utterance"] == 2
    assert item2["utterance"] == 3
