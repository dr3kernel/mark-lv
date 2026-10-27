"""
actions/routine_action.py — Ferramenta de gerenciamento e consulta de rotinas para o Gemini Live.

Implementa a ferramenta 'manage_routine' (Etapa 4.5.3 / Decisão D6), permitindo
listar, consultar status, executar (com disparo real ou simulação dry-run),
habilitar (sob portão humano de confirmação no HUD) e desabilitar rotinas.

Utiliza exclusivamente a fachada pública de RoutineHostManager via get_active_host().
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from core import confirm
from core.routine_host import RoutineHostManager, get_active_host

logger = logging.getLogger("jarvis.actions.routine")

ALLOWED_ACTIONS = {"list", "run", "enable", "disable", "status"}
ALLOWED_PARAMS = {"action", "routine_id", "dry_run"}


def manage_routine(
    parameters: Optional[Dict[str, Any]] = None,
    player: Any = None,
    speak: Any = None,
    response: Any = None,
    session_memory: Any = None,
    **kwargs: Any,
) -> str:
    """Handler da ferramenta manage_routine.

    Parâmetros esperados em `parameters`:
    - action (str): 'list', 'run', 'enable', 'disable' ou 'status'.
    - routine_id (str, opcional): identificador da rotina alvo.
    - dry_run (bool, opcional): se True, executa apenas em modo de simulação sem efeitos externos.
    """
    if parameters is None or not isinstance(parameters, dict):
        return "[ERRO] Parâmetros inválidos: esperado dicionário de argumentos."

    # 1. Validação estrita de parâmetros inesperados
    unexpected = set(parameters.keys()) - ALLOWED_PARAMS
    if unexpected:
        return f"[ERRO] Parâmetros não reconhecidos para 'manage_routine': {', '.join(sorted(unexpected))}."

    # 2. Validação da ação
    action_raw = parameters.get("action")
    if not isinstance(action_raw, str) or action_raw.lower().strip() not in ALLOWED_ACTIONS:
        return f"[ERRO] Ação inválida. Operações permitidas: {', '.join(sorted(ALLOWED_ACTIONS))}."
    action = action_raw.lower().strip()

    # 3. Validação de dry_run (booleano estrito, sem coerção)
    dry_run_val = parameters.get("dry_run", False)
    if dry_run_val is not None and not isinstance(dry_run_val, bool):
        return "[ERRO] O parâmetro 'dry_run' deve ser um booleano estrito (True ou False)."
    dry_run = bool(dry_run_val) if dry_run_val is not None else False

    # 4. Validação de routine_id
    routine_id: Optional[str] = None
    if "routine_id" in parameters and parameters["routine_id"] is not None:
        raw_id = parameters["routine_id"]
        if not isinstance(raw_id, str):
            return "[ERRO] O parâmetro 'routine_id' deve ser uma string."
        routine_id = raw_id.strip()

    if action in ("run", "enable", "disable") and not routine_id:
        return f"[ERRO] O parâmetro 'routine_id' é obrigatório para a operação '{action}'."

    # 5. Obtenção da fachada do host ativo
    host: Optional[RoutineHostManager] = get_active_host()
    if host is None:
        return "O subsistema de rotinas está indisponível (host não inicializado)."

    try:
        st = host.status
    except Exception as exc:
        logger.warning(f"Erro ao obter status do host de rotinas: {exc}")
        return f"[ERRO] Falha ao consultar o estado do motor de rotinas: {exc}"

    if not st.enabled:
        return "O subsistema de rotinas está desativado."

    # ── Operação: list ────────────────────────────────────────────────────────
    if action == "list":
        try:
            routines = host.list_routines()
        except Exception as exc:
            return f"[ERRO] Falha ao listar rotinas: {exc}"

        if not routines:
            return "Nenhuma rotina cadastrada no momento."

        lines = ["Rotinas cadastradas:"]
        for r in routines:
            r_id = r.get("id", "sem-id")
            name = r.get("name", r_id)
            enabled_str = "ativa" if r.get("enabled", False) else "inativa"
            trigger_type = r.get("trigger", {}).get("type", "manual")
            lines.append(f"- {name} (id: {r_id}): {enabled_str} | gatilho: {trigger_type}")
        return "\n".join(lines)

    # ── Operação: status ──────────────────────────────────────────────────────
    if action == "status":
        if not routine_id:
            sched_state = st.scheduler_state
            active_cnt = st.active_routines_count
            quar_str = "ativa" if st.is_quarantined else "inativa"
            kill_str = "ativa" if st.is_killed else "inativa"
            return (
                f"Status global do subsistema: Agendador {sched_state}, {active_cnt} rotina(s) ativa(s). "
                f"Quarentena: {quar_str}. Parada de emergência: {kill_str}."
            )

        try:
            routines = host.list_routines()
        except Exception as exc:
            return f"[ERRO] Falha ao consultar rotina '{routine_id}': {exc}"

        found = next((r for r in routines if r.get("id") == routine_id), None)
        if not found:
            return f"Rotina '{routine_id}' não encontrada."

        r_name = found.get("name", routine_id)
        r_enabled = "ativa" if found.get("enabled", False) else "inativa"
        r_trigger = found.get("trigger", {}).get("type", "manual")
        step_count = len(found.get("steps", []))
        quar_note = " [ALERTA: sistema em quarentena]" if st.is_quarantined else ""
        kill_note = " [ALERTA: parada de emergência ativa]" if st.is_killed else ""
        return (
            f"Rotina '{r_name}' (id: {routine_id}): {r_enabled} | gatilho: {r_trigger} | "
            f"{step_count} passo(s).{quar_note}{kill_note}"
        )

    # ── Operação: disable ─────────────────────────────────────────────────────
    if action == "disable":
        try:
            routines = host.list_routines()
        except Exception as exc:
            return f"[ERRO] Falha ao consultar rotina '{routine_id}': {exc}"

        found = next((r for r in routines if r.get("id") == routine_id), None)
        if not found:
            return f"Rotina '{routine_id}' não encontrada."

        try:
            ok = host.disable_routine(routine_id)
        except Exception as exc:
            return f"[ERRO] Falha ao desabilitar rotina '{routine_id}': {exc}"

        if ok:
            return (
                f"Rotina '{routine_id}' desabilitada com sucesso. "
                "(Nota: caso houvesse execução em andamento, sua conclusão não é cancelada retroativamente por esta ação)."
            )
        return f"Não foi possível desabilitar a rotina '{routine_id}'."

    # ── Operação: enable ──────────────────────────────────────────────────────
    if action == "enable":
        try:
            routines = host.list_routines()
        except Exception as exc:
            return f"[ERRO] Falha ao consultar rotina '{routine_id}': {exc}"

        found = next((r for r in routines if r.get("id") == routine_id), None)
        if not found:
            return f"Rotina '{routine_id}' não encontrada."

        if st.is_quarantined:
            return f"[BLOQUEADO] Não é possível habilitar a rotina '{routine_id}': sistema em quarentena de segurança."

        if st.is_killed:
            return f"[BLOQUEADO] Não é possível habilitar a rotina '{routine_id}': parada de emergência ativa."

        if confirm.pending_title():
            return (
                f"Já existe uma confirmação pendente na tela ('{confirm.pending_title()}'). "
                "Por favor, resolva-a no HUD antes de solicitar outra."
            )

        def _do_enable() -> str:
            try:
                ok_enable = host.enable_routine(routine_id, user_approval=lambda: True)
                if ok_enable:
                    return f"Rotina '{routine_id}' habilitada com sucesso pelo operador."
                return f"Não foi possível habilitar a rotina '{routine_id}'."
            except Exception as exc:
                return f"Falha ao habilitar rotina '{routine_id}': {exc}"

        r_name = found.get("name", routine_id)
        return confirm.request(
            key=f"enable_routine_{routine_id}",
            title=f"Habilitar rotina: {r_name}",
            detail=f"Ativação da rotina '{routine_id}' para execução periódica e manual.",
            run=_do_enable,
        )

    # ── Operação: run ─────────────────────────────────────────────────────────
    if action == "run":
        try:
            routines = host.list_routines()
        except Exception as exc:
            return f"[ERRO] Falha ao consultar rotina '{routine_id}': {exc}"

        found = next((r for r in routines if r.get("id") == routine_id), None)
        if not found:
            return f"Rotina '{routine_id}' não encontrada."

        if st.is_quarantined:
            return f"[BLOQUEADO] Execução recusada: o sistema de rotinas está em quarentena de segurança."

        if st.is_killed:
            return f"[BLOQUEADO] Execução recusada: parada de emergência ativa."

        is_enabled = bool(found.get("enabled", False))
        if not is_enabled:
            if not dry_run:
                return (
                    f"[RECUSADO] A rotina '{routine_id}' está desabilitada. Execução real recusada. "
                    "Para simular sem produzir efeitos externos, execute com dry_run=True."
                )

        # Disparo vigiado com timeout determinístico de 20s
        try:
            res = host.execute_routine_manual_threadsafe(
                routine_id,
                dry_run=dry_run,
                timeout_seconds=20.0,
            )
        except Exception as exc:
            return f"[FALHA] Erro operacional ao despachar rotina '{routine_id}': {exc}"

        if not isinstance(res, dict):
            return f"[FALHA] Resposta inesperada do motor para a rotina '{routine_id}'."

        status_code = res.get("status")
        if status_code == "timeout":
            phase = res.get("phase", "desconhecida")
            indeterminate = bool(res.get("indeterminate", True))
            raw_cancel = str(res.get("cancel_status") or ("pendente" if res.get("cancel_pending") else "concluído")).lower()
            cancel_status = "pendente" if raw_cancel in ("pending", "pendente") else "concluído"
            sub_state = "execução subjacente incerta" if indeterminate else "interrompido na fila antes de despachar"
            return (
                f"[TIMEOUT] A rotina '{routine_id}' atingiu o tempo limite de 20s. "
                f"Fase: {phase}. Estado: {sub_state}. Cancelamento: {cancel_status}."
            )
        elif status_code == "blocked":
            reason = res.get("reason", "motivo não especificado")
            return f"[BLOQUEADO] Execução da rotina '{routine_id}' bloqueada: {reason}."
        elif status_code == "error":
            msg = res.get("message", res.get("error", "falha na execução"))
            return f"[FALHA] Falha na execução da rotina '{routine_id}': {msg}."
        elif status_code == "disabled":
            return f"[DESATIVADO] {res.get('error', 'Motor de rotinas desativado')}."
        elif status_code == "not_found":
            return f"Rotina '{routine_id}' não encontrada no motor."
        else:
            overall = res.get("overall_status", res.get("status", "concluído"))
            step_count = len(res.get("steps", []))
            sim_tag = " (simulação dry-run)" if dry_run else ""
            return f"[CONCLUÍDO] Rotina '{routine_id}' finalizada{sim_tag}. Desfecho: {overall} ({step_count} passo(s) executado(s))."

    return f"[ERRO] Ação não implementada: {action}."


TOOL = {
    "name": "manage_routine",
    "description": "Gerencia e consulta rotinas automatizadas do JARVIS: lista rotinas cadastradas, consulta status, executa rotinas com simulação ou disparo manual, e habilita ou desabilita rotinas.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Operação a executar: 'list', 'run', 'enable', 'disable' ou 'status'."
            },
            "routine_id": {
                "type": "STRING",
                "description": "Identificador da rotina (obrigatório para 'run', 'enable', 'disable', opcional para 'status')."
            },
            "dry_run": {
                "type": "BOOLEAN",
                "description": "Se True, executa a rotina apenas em modo de simulação (dry-run), sem disparar ações com efeito colateral externo."
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": manage_routine,
}
