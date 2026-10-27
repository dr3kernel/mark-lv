"""
tests/test_routine_action.py — Testes unitários para a ferramenta manage_routine (Etapa 4.5.3-A)

Testes isolados com mocks:
- Descoberta e schema da ferramenta TOOL.
- Validação estrita de payload (parâmetros inesperados, ação inválida, tipos inválidos).
- Resposta quando host é None ou desativado.
- Operação 'list' (vazia e com rotinas).
- Operação 'status' (global e por ID, encontrada e não encontrada).
- Operação 'disable' (sucesso, não encontrada, erro).
- Operação 'enable' (portão de confirmação, recusa, aprovação humana, quarentena, emergência, banner pendente).
- Operação 'run':
  - Rotina desabilitada com dry_run=False recusada.
  - Rotina desabilitada com dry_run=True permitida (simulação).
  - Rotina habilitada com dry_run=False executada.
  - Bloqueio por quarentena e kill switch.
  - Tratamento de timeout determinístico com classificação de estado subjacente.
  - Isolamento de falhas e exceções (sem crash da sessão Live).
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from actions.routine_action import TOOL, manage_routine
from core.routine_host import HostStatus


# ── Utilitários de Mock ───────────────────────────────────────────────────────

def _make_mock_host(
    enabled: bool = True,
    routines: Optional[List[Dict[str, Any]]] = None,
    is_killed: bool = False,
    is_quarantined: bool = False,
    scheduler_state: str = "RUNNING",
    active_routines_count: int = 1,
) -> MagicMock:
    host = MagicMock()
    host.status = HostStatus(
        enabled=enabled,
        scheduler_state=scheduler_state,
        is_killed=is_killed,
        is_quarantined=is_quarantined,
        session_connected=True,
        active_routines_count=active_routines_count,
    )
    host.list_routines.return_value = routines if routines is not None else [
        {
            "id": "morning_briefing",
            "name": "Briefing Matinal",
            "enabled": True,
            "trigger": {"type": "clock", "time": "08:00"},
            "steps": [{"step_id": "s1", "tool": "weather_report"}],
        },
        {
            "id": "nightly_cleanup",
            "name": "Limpeza Noturna",
            "enabled": False,
            "trigger": {"type": "clock", "time": "23:00"},
            "steps": [{"step_id": "s1", "tool": "system_status"}],
        },
    ]
    host.disable_routine.return_value = True
    host.enable_routine.return_value = True
    host.execute_routine_manual_threadsafe.return_value = {
        "status": "completed",
        "steps": [{"step_id": "s1", "status": "completed"}],
    }
    return host


# ── 1. Contrato e Descoberta da Ferramenta ───────────────────────────────────

def test_tool_declaration_contract():
    """Valida que TOOL cumpre o contrato do ActionLoader e do PayloadGuard."""
    assert TOOL["name"] == "manage_routine"
    assert "description" in TOOL and len(TOOL["description"]) > 10
    assert callable(TOOL["handler"])

    params = TOOL["parameters"]
    assert params.get("type") == "OBJECT"
    assert "action" in params["required"]
    props = params["properties"]
    assert props["action"]["type"] == "STRING"
    assert props["routine_id"]["type"] == "STRING"
    assert props["dry_run"]["type"] == "BOOLEAN"


# ── 2. Validação Rigorosa de Payload ──────────────────────────────────────────

def test_payload_validation_invalid_type():
    """Parâmetros que não são dicionários retornam mensagem de erro sem exceção."""
    assert "[ERRO]" in manage_routine(None)
    assert "[ERRO]" in manage_routine("not_a_dict")  # type: ignore


def test_payload_validation_unexpected_parameters():
    """Parâmetros adicionais não declarados são rejeitados defensivamente."""
    res = manage_routine({"action": "list", "malicious_injection": "value"})
    assert "[ERRO]" in res
    assert "não reconhecidos" in res


def test_payload_validation_invalid_action():
    """Ações desconhecidas ou vazias são rejeitadas com a lista de ações permitidas."""
    res = manage_routine({"action": "drop_database"})
    assert "[ERRO]" in res
    assert "Ação inválida" in res

    res_empty = manage_routine({"action": ""})
    assert "[ERRO]" in res_empty


def test_payload_validation_dry_run_type_strict():
    """dry_run deve ser booleano estrito (rejeita strings 'true', int 1, etc.)."""
    res1 = manage_routine({"action": "list", "dry_run": "true"})
    assert "[ERRO]" in res1
    assert "booleano estrito" in res1

    res2 = manage_routine({"action": "list", "dry_run": 1})
    # Em Python bool é subclasse de int, mas int 1 não é bool
    assert "[ERRO]" in res2
    assert "booleano estrito" in res2


def test_payload_validation_routine_id_type_strict():
    """routine_id deve ser string se fornecido."""
    res = manage_routine({"action": "status", "routine_id": 123})
    assert "[ERRO]" in res
    assert "deve ser uma string" in res


def test_payload_validation_missing_routine_id_for_targeted_actions():
    """run, enable e disable exigem obrigatoriamente routine_id."""
    for act in ("run", "enable", "disable"):
        res = manage_routine({"action": act})
        assert "[ERRO]" in res
        assert "obrigatório" in res


# ── 3. Host Ausente ou Desativado ─────────────────────────────────────────────

def test_host_none_returns_graceful_message():
    """Quando get_active_host() retorna None, responde de forma amigável sem exceção."""
    with patch("actions.routine_action.get_active_host", return_value=None):
        res = manage_routine({"action": "list"})
        assert "indisponível" in res


def test_host_disabled_returns_graceful_message():
    """Quando o host está com enabled=False, responde que o subsistema está desativado."""
    mock_host = _make_mock_host(enabled=False)
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "list"})
        assert "desativado" in res


# ── 4. Operação 'list' ────────────────────────────────────────────────────────

def test_operation_list_success():
    """Lista rotinas cadastradas de forma concisa e amigável."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "list"})
        assert "Rotinas cadastradas:" in res
        assert "Briefing Matinal (id: morning_briefing): ativa" in res
        assert "Limpeza Noturna (id: nightly_cleanup): inativa" in res


def test_operation_list_empty():
    """Lista vazia retorna mensagem informativa sem falhas."""
    mock_host = _make_mock_host(routines=[])
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "list"})
        assert "Nenhuma rotina cadastrada" in res


# ── 5. Operação 'status' ──────────────────────────────────────────────────────

def test_operation_status_global():
    """Status sem routine_id retorna estado operacional global imutável."""
    mock_host = _make_mock_host(scheduler_state="RUNNING", active_routines_count=3)
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "status"})
        assert "Status global do subsistema" in res
        assert "Agendador RUNNING" in res
        assert "3 rotina(s) ativa(s)" in res
        assert "Quarentena: inativa" in res
        assert "Parada de emergência: inativa" in res


def test_operation_status_specific_routine_found():
    """Status com routine_id válido retorna detalhe da rotina."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "status", "routine_id": "morning_briefing"})
        assert "Rotina 'Briefing Matinal' (id: morning_briefing): ativa" in res
        assert "gatilho: clock" in res
        assert "1 passo(s)" in res


def test_operation_status_specific_routine_not_found():
    """Status com routine_id inexistente informa que não foi encontrada."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "status", "routine_id": "inexistent_id"})
        assert "não encontrada" in res


# ── 6. Operação 'disable' ─────────────────────────────────────────────────────

def test_operation_disable_success():
    """Desabilitação com sucesso chama o host e não afirma cancelamento retroativo."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "disable", "routine_id": "morning_briefing"})
        mock_host.disable_routine.assert_called_once_with("morning_briefing")
        assert "desabilitada com sucesso" in res
        assert "não é cancelada retroativamente" in res


def test_operation_disable_routine_not_found():
    """Desabilitação de rotina inexistente não executa mutação."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "disable", "routine_id": "unknown_id"})
        mock_host.disable_routine.assert_not_called()
        assert "não encontrada" in res


# ── 7. Operação 'enable' e Portão de Confirmação ──────────────────────────────

def test_operation_enable_requests_human_confirmation_via_ui():
    """Habilitação nunca ativa diretamente: aciona core.confirm.request com callback."""
    mock_host = _make_mock_host()
    captured_run = {}

    def _mock_request(key, title, detail, run):
        captured_run["key"] = key
        captured_run["title"] = title
        captured_run["run"] = run
        return f"[CONFIRMATION_PENDING] Solicitação de tela para: {title}"

    with patch("actions.routine_action.get_active_host", return_value=mock_host), \
         patch("core.confirm.pending_title", return_value=""), \
         patch("core.confirm.request", side_effect=_mock_request):

        res = manage_routine({"action": "enable", "routine_id": "nightly_cleanup"})

        # Confirma que a rotina AINDA NÃO foi ativada
        mock_host.enable_routine.assert_not_called()
        assert "[CONFIRMATION_PENDING]" in res
        assert captured_run["key"] == "enable_routine_nightly_cleanup"

        # Simula o clique do usuário no CONFIRM da interface:
        result_run = captured_run["run"]()
        mock_host.enable_routine.assert_called_once()
        # Verifica que user_approval recebido é um callable
        _, kwargs = mock_host.enable_routine.call_args
        assert callable(kwargs.get("user_approval"))
        assert kwargs["user_approval"]() is True
        assert "habilitada com sucesso" in result_run


def test_operation_enable_blocked_if_confirmation_already_pending():
    """Se já há confirmação esperando na tela, recusa empilhamento."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host), \
         patch("core.confirm.pending_title", return_value="Reiniciar Computador"):

        res = manage_routine({"action": "enable", "routine_id": "nightly_cleanup"})
        mock_host.enable_routine.assert_not_called()
        assert "Já existe uma confirmação pendente" in res
        assert "Reiniciar Computador" in res


def test_operation_enable_blocked_in_quarantine_or_kill_switch():
    """Habilitação é sumariamente bloqueada se o sistema estiver em quarentena ou parada de emergência."""
    # 1. Quarentena ativa
    mock_quar = _make_mock_host(is_quarantined=True)
    with patch("actions.routine_action.get_active_host", return_value=mock_quar):
        res = manage_routine({"action": "enable", "routine_id": "nightly_cleanup"})
        assert "[BLOQUEADO]" in res
        assert "quarentena" in res

    # 2. Kill switch ativo
    mock_kill = _make_mock_host(is_killed=True)
    with patch("actions.routine_action.get_active_host", return_value=mock_kill):
        res = manage_routine({"action": "enable", "routine_id": "nightly_cleanup"})
        assert "[BLOQUEADO]" in res
        assert "parada de emergência" in res


def test_operation_enable_routine_not_found():
    """Habilitação de rotina inexistente não aciona confirm."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host), \
         patch("core.confirm.request") as mock_req:
        res = manage_routine({"action": "enable", "routine_id": "not_there"})
        mock_req.assert_not_called()
        assert "não encontrada" in res


# ── 8. Operação 'run' e Políticas de Execução ─────────────────────────────────

def test_operation_run_disabled_routine_refused_when_dry_run_false():
    """Rotina desabilitada com dry_run=False é RECUSADA sem acionar o motor."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        # 'nightly_cleanup' está desabilitada no mock
        res = manage_routine({"action": "run", "routine_id": "nightly_cleanup", "dry_run": False})
        mock_host.execute_routine_manual_threadsafe.assert_not_called()
        assert "[RECUSADO]" in res
        assert "está desabilitada" in res
        assert "execute com dry_run=True" in res


def test_operation_run_disabled_routine_allowed_with_dry_run_true():
    """Rotina desabilitada com dry_run=True é PERMITIDA para simulação segura."""
    mock_host = _make_mock_host()
    mock_host.execute_routine_manual_threadsafe.return_value = {
        "status": "completed",
        "dry_run": True,
        "steps": [{"step_id": "s1", "status": "dry_run_success"}],
    }
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "run", "routine_id": "nightly_cleanup", "dry_run": True})
        mock_host.execute_routine_manual_threadsafe.assert_called_once_with(
            "nightly_cleanup", dry_run=True, timeout_seconds=20.0
        )
        assert "[CONCLUÍDO]" in res
        assert "simulação dry-run" in res


def test_operation_run_enabled_routine_real_execution():
    """Rotina habilitada com dry_run=False executa normalmente."""
    mock_host = _make_mock_host()
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing", "dry_run": False})
        mock_host.execute_routine_manual_threadsafe.assert_called_once_with(
            "morning_briefing", dry_run=False, timeout_seconds=20.0
        )
        assert "[CONCLUÍDO]" in res
        assert "1 passo(s)" in res


def test_operation_run_blocked_in_quarantine_or_kill_switch():
    """Disparo manual é bloqueado sumariamente sob quarentena ou parada de emergência."""
    # 1. Quarentena
    mock_quar = _make_mock_host(is_quarantined=True)
    with patch("actions.routine_action.get_active_host", return_value=mock_quar):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing"})
        mock_quar.execute_routine_manual_threadsafe.assert_not_called()
        assert "[BLOQUEADO]" in res
        assert "quarentena" in res

    # 2. Kill switch
    mock_kill = _make_mock_host(is_killed=True)
    with patch("actions.routine_action.get_active_host", return_value=mock_kill):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing"})
        mock_kill.execute_routine_manual_threadsafe.assert_not_called()
        assert "[BLOQUEADO]" in res
        assert "parada de emergência" in res


def test_operation_run_timeout_classification_and_uncertain_outcome():
    """Timeout do host classifica o estado subjacente sem alegar cancelamento falso."""
    mock_host = _make_mock_host()
    mock_host.execute_routine_manual_threadsafe.return_value = {
        "status": "timeout",
        "routine_id": "morning_briefing",
        "phase": "dispatching",
        "indeterminate": True,
        "cancel_status": "pending",
        "cancel_pending": True,
        "error": "Execução excedeu 20s",
    }
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing"})
        assert "[TIMEOUT]" in res
        assert "Fase: dispatching" in res
        assert "execução subjacente incerta" in res
        assert "Cancelamento: pendente" in res


def test_operation_run_blocked_by_engine_feedback():
    """Quando o host/engine retorna status='blocked', reporta claramente o motivo."""
    mock_host = _make_mock_host()
    mock_host.execute_routine_manual_threadsafe.return_value = {
        "status": "blocked",
        "reason": "emergency_stop_active",
    }
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing"})
        assert "[BLOQUEADO]" in res
        assert "emergency_stop_active" in res


def test_operation_run_error_fault_isolation():
    """Se o host lançar exceção inesperada, manage_routine captura sem derrubar o processo."""
    mock_host = _make_mock_host()
    mock_host.execute_routine_manual_threadsafe.side_effect = RuntimeError("Falha de rede interna simulada")
    with patch("actions.routine_action.get_active_host", return_value=mock_host):
        res = manage_routine({"action": "run", "routine_id": "morning_briefing"})
        assert "[FALHA]" in res
        assert "Falha de rede interna simulada" in res
