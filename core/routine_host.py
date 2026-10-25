"""
core/routine_host.py — Adaptador Isolado de Hospedagem de Rotinas (Etapa 4.4 Parte A)

Encapsula a orquestração e o ciclo de vida do RoutineEngine e RoutineScheduler,
isolando o processo principal (main.py) de detalhes de baixo nível e garantindo
conformidade estrita com o modelo de segurança, política default-off e isolamento de falhas.

Dependências externas entram exclusivamente por injeção:
- tool_executor (execução real de ferramentas)
- confirm_fn (portão de confirmação com operador)
- predicados de ocupação (speech_in_progress, tool_in_flight, session_connected, is_online)
- relógios (civil e monotônico)
- logger de auditoria

Proibido:
- Não importa main, ui, PyQt6 nem executa código arbitrário (eval/exec/subprocess/shell).
- Não emite áudio, TTS nem injeta mensagens textuais na conversação do modelo.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Set

from core.routine_engine import ALLOWLIST_V1, RoutineEngine, RoutineSecurityError, mask_sensitive_data
from core.routine_scheduler import RoutineScheduler, SchedulerState

logger = logging.getLogger("jarvis.routine_host")


@dataclass(frozen=True)
class HostStatus:
    """Visão de telemetria somente leitura do estado do hospedeiro de rotinas."""

    enabled: bool
    scheduler_state: str
    is_killed: bool
    is_quarantined: bool
    session_connected: bool
    active_routines_count: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "scheduler_state": self.scheduler_state,
            "is_killed": self.is_killed,
            "is_quarantined": self.is_quarantined,
            "session_connected": self.session_connected,
            "active_routines_count": self.active_routines_count,
        }


def read_routines_enabled_flag(config_path: str | Path = "config/routines_config.json") -> bool:
    """Lê a flag booleana de ativação com falha segura estrita (Decisão C1 e Bloco A3).

    Somente retorna True se:
    1. O arquivo existir e for legível.
    2. O conteúdo for um JSON válido contendo a chave "enabled".
    3. O valor for estritamente do tipo bool e igual a True.
    Qualquer outra condição (ausente, erro de leitura, tipo incorreto ex: int ou str) resulta em False.
    """
    path = Path(config_path)
    if not path.is_file():
        return False

    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        if isinstance(data, dict):
            val = data.get("enabled")
            # Validação estrita de tipo: booleano real, não int (bool é subclasse de int em Python)
            if type(val) is bool and val is True:
                return True
        return False
    except Exception:
        return False


class RoutineHostManager:
    """Gerenciador hospedeiro para RoutineEngine e RoutineScheduler."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        engine: Optional[RoutineEngine] = None,
        scheduler: Optional[RoutineScheduler] = None,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        confirm_fn: Optional[Callable[[str, str, str, Callable[[], None]], None]] = None,
        is_speech_in_progress: Optional[Callable[[], bool]] = None,
        is_tool_in_flight: Optional[Callable[[], bool]] = None,
        is_session_connected: Optional[Callable[[], bool]] = None,
        is_online: Optional[Callable[[], bool]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        audit_logger: Optional[Callable[[str], None]] = None,
        default_tool_timeout_seconds: float = 30.0,
        confirm_timeout_seconds: float = 60.0,
    ) -> None:
        self._enabled: bool = bool(enabled)
        self.engine: Optional[RoutineEngine] = engine if self._enabled else None
        self.scheduler: Optional[RoutineScheduler] = scheduler if self._enabled else None
        self.tool_executor = tool_executor
        self.confirm_fn = confirm_fn

        self._is_speech_in_progress = is_speech_in_progress or (lambda: False)
        self._is_tool_in_flight = is_tool_in_flight or (lambda: False)
        self._is_session_connected_pred = is_session_connected or (lambda: False)
        self._is_online = is_online or (lambda: True)
        self.clock = clock or datetime.now
        self.audit_logger = audit_logger or (lambda msg: logger.info(msg))
        self.default_tool_timeout_seconds = default_tool_timeout_seconds
        self.confirm_timeout_seconds = confirm_timeout_seconds

        self._internal_session_connected: bool = False
        self._started: bool = False

    # ── Auditoria Segura ─────────────────────────────────────────────────────

    def log_audit(self, event_type: str, details: Dict[str, Any]) -> None:
        """Registra eventos do hospedeiro aplicando mascaramento estrito de dados sensíveis."""
        safe_details = mask_sensitive_data(details)
        msg = f"[ROUTINE_HOST_AUDIT] event={event_type} | {json.dumps(safe_details, ensure_ascii=False)}"
        self.audit_logger(msg)

    # ── Fábrica a partir de Configuração (C1, C2) ─────────────────────────────

    @classmethod
    def create_from_config(
        cls,
        *,
        config_path: str | Path = "config/routines_config.json",
        routines_path: str | Path = "config/routines.json",
        ledger_path: str | Path = "memory/routines_ledger.json",
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        confirm_fn: Optional[Callable[[str, str, str, Callable[[], None]], None]] = None,
        is_speech_in_progress: Optional[Callable[[], bool]] = None,
        is_tool_in_flight: Optional[Callable[[], bool]] = None,
        is_session_connected: Optional[Callable[[], bool]] = None,
        is_online: Optional[Callable[[], bool]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        monotonic_clock: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], Awaitable[None]]] = None,
        audit_logger: Optional[Callable[[str], None]] = None,
        default_tool_timeout_seconds: float = 30.0,
        confirm_timeout_seconds: float = 60.0,
    ) -> RoutineHostManager:
        """Cria uma instância do host baseada na flag de configuração.

        Se a flag for False (ou inválida), nenhum arquivo de rotinas ou ledger é lido,
        e nenhum engine ou scheduler é instanciado (zero efeito).
        """
        enabled = read_routines_enabled_flag(config_path)
        if not enabled:
            return cls(
                enabled=False,
                tool_executor=tool_executor,
                confirm_fn=confirm_fn,
                is_speech_in_progress=is_speech_in_progress,
                is_tool_in_flight=is_tool_in_flight,
                is_session_connected=is_session_connected,
                is_online=is_online,
                clock=clock,
                audit_logger=audit_logger,
                default_tool_timeout_seconds=default_tool_timeout_seconds,
                confirm_timeout_seconds=confirm_timeout_seconds,
            )

        # Flag enabled=True: inicialização controlada dos componentes
        host_instance: Optional[RoutineHostManager] = None

        def _dispatch_bridge(tool: str, params: Dict[str, Any]) -> Any:
            assert host_instance is not None
            return host_instance._dispatch_tool(tool, params)

        def _confirm_bridge(action: str, desc: str, details: str, on_ok: Callable[[], None]) -> None:
            assert host_instance is not None
            host_instance._confirm_gate(action, desc, details, on_ok)

        def _effective_session_connected() -> bool:
            assert host_instance is not None
            return host_instance._is_effective_session_connected()

        engine = RoutineEngine(
            config_path=routines_path,
            ledger_path=ledger_path,
            tool_dispatcher=_dispatch_bridge,
            confirm_gate=_confirm_bridge,
            clock=clock,
            is_speech_in_progress=is_speech_in_progress,
            is_tool_in_flight=is_tool_in_flight,
            is_session_connected=_effective_session_connected,
            audit_logger=audit_logger,
        )

        scheduler = RoutineScheduler(
            engine=engine,
            clock=clock,
            monotonic_clock=monotonic_clock,
            sleep_fn=sleep_fn,
            audit_logger=audit_logger,
        )

        host_instance = cls(
            enabled=True,
            engine=engine,
            scheduler=scheduler,
            tool_executor=tool_executor,
            confirm_fn=confirm_fn,
            is_speech_in_progress=is_speech_in_progress,
            is_tool_in_flight=is_tool_in_flight,
            is_session_connected=is_session_connected,
            is_online=is_online,
            clock=clock,
            audit_logger=audit_logger,
            default_tool_timeout_seconds=default_tool_timeout_seconds,
            confirm_timeout_seconds=confirm_timeout_seconds,
        )
        return host_instance

    # ── Predicados Internos ──────────────────────────────────────────────────

    def _is_effective_session_connected(self) -> bool:
        """Determina se a sessão está conectada combinando notificação e predicado externo."""
        return self._internal_session_connected or bool(self._is_session_connected_pred())

    # ── Despacho Vigiado com Defesa em Profundidade (C4) ──────────────────────

    async def _dispatch_tool(self, tool: str, parameters: Dict[str, Any]) -> Any:
        """Despacha chamada de ferramenta aplicando allowlist e isolamento total de exceções."""
        # 1. Defesa em profundidade: validação estrita de allowlist
        if tool not in ALLOWLIST_V1:
            self.log_audit("TOOL_DISPATCH_DISALLOWED", {"tool": tool})
            return {
                "status": "failed",
                "tool": tool,
                "error": f"Ferramenta '{tool}' não permitida pela política estrita ALLOWLIST_V1.",
            }

        if self.tool_executor is None:
            self.log_audit("TOOL_DISPATCH_NO_EXECUTOR", {"tool": tool})
            return {
                "status": "failed",
                "tool": tool,
                "error": "Nenhum executor de ferramentas configurado no hospedeiro.",
            }

        # 2. Execução vigiada com timeout determinístico
        timeout_s = float(parameters.get("timeout_s", self.default_tool_timeout_seconds))
        try:
            res = self.tool_executor(tool, parameters)
            if asyncio.iscoroutine(res):
                res = await asyncio.wait_for(res, timeout=timeout_s)
            return res
        except asyncio.TimeoutError:
            self.log_audit("TOOL_DISPATCH_TIMEOUT", {"tool": tool, "timeout_s": timeout_s})
            return {
                "status": "failed",
                "tool": tool,
                "error": f"Execução da ferramenta '{tool}' excedeu o timeout de {timeout_s}s.",
            }
        except asyncio.CancelledError:
            self.log_audit("TOOL_DISPATCH_CANCELLED", {"tool": tool})
            raise
        except Exception as exc:
            self.log_audit("TOOL_DISPATCH_EXCEPTION", {"tool": tool, "error": str(exc)})
            return {
                "status": "failed",
                "tool": tool,
                "error": f"Falha operacional ao executar '{tool}': {str(exc)}",
            }

    # ── Confirmação Assíncrona (C5) ──────────────────────────────────────────

    def _confirm_gate(
        self,
        action_name: str,
        description: str,
        details: str,
        on_confirm: Callable[[], None],
    ) -> None:
        """Ponte de confirmação assíncrona. Sem confirm_fn (headless) ou sem resposta, nega."""
        if self.confirm_fn is None:
            self.log_audit("CONFIRMATION_DENIED_NO_HANDLER", {"action": action_name})
            return

        try:
            self.confirm_fn(action_name, description, details, on_confirm)
        except Exception as exc:
            self.log_audit("CONFIRMATION_INVOKE_ERROR", {"action": action_name, "error": str(exc)})

    # ── Ciclo de Vida da Aplicação (C2, C3, C8) ──────────────────────────────

    def start(self) -> None:
        """Inicia o agendador caso o host esteja habilitado (idempotente)."""
        if not self._enabled or self.scheduler is None or self.engine is None:
            return

        if self._started:
            return

        self._started = True
        self.engine.load_routines()
        self.scheduler.enable()
        self.scheduler.start()
        self.log_audit("HOST_STARTED", {})

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Encerra graciosamente o agendador e o motor (idempotente e limitado)."""
        if not self._enabled or self.scheduler is None:
            self._started = False
            return

        self.log_audit("HOST_SHUTDOWN_INITIATED", {"timeout": timeout})
        try:
            await self.scheduler.shutdown()
        except Exception as exc:
            self.log_audit("HOST_SHUTDOWN_ERROR", {"error": str(exc)})
        finally:
            self._started = False
            self.log_audit("HOST_SHUTDOWN_COMPLETED", {})

    # ── Notificações de Sessão Live (C3) ─────────────────────────────────────

    def notify_session_connected(self) -> None:
        """Notifica que a sessão Gemini Live foi conectada e processa boot condicionado."""
        if not self._enabled:
            return

        self._internal_session_connected = True
        self.log_audit("SESSION_CONNECTED", {})

        # O boot só dispara se estiver online e habilitado
        if self.engine is not None and self._is_online():
            self.engine.notify_boot()

    def notify_session_lost(self) -> None:
        """Notifica que a sessão Gemini Live caiu ou foi encerrada (ex: GoAway)."""
        if not self._enabled:
            return

        self._internal_session_connected = False
        self.log_audit("SESSION_LOST", {})

    # ── Paradas de Emergência e Retomada (C6 e Bloco A2) ──────────────────────

    def emergency_stop(self, reason: str = "emergency_stop") -> None:
        """Parada de emergência global: paralisa motor e scheduler imediatamente (idempotente)."""
        if not self._enabled:
            return

        self.log_audit("EMERGENCY_STOP_TRIGGERED", {"reason": reason})
        if self.engine is not None:
            self.engine.stop_all(reason=reason)
        if self.scheduler is not None:
            self.scheduler.pause()

    async def resume_after_emergency(
        self,
        user_approval: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Retoma operações após emergência mediante aprovação obrigatória do operador via Callable."""
        if not self._enabled:
            return False

        # Validação estrita: booleanos literais soltos são terminantemente proibidos
        if isinstance(user_approval, bool):
            self.log_audit("RESUME_AFTER_EMERGENCY_DENIED", {"reason": "Booleanos literais são proibidos em produção."})
            raise RoutineSecurityError(
                "Booleanos literais são proibidos em produção; retomada de emergência requer aprovação explícita via callable dinâmico ou confirmação interativa."
            )

        approved = False
        if callable(user_approval):
            try:
                approved = bool(user_approval())
            except Exception as exc:
                self.log_audit("RESUME_CALLBACK_ERROR", {"error": str(exc)})
                approved = False
        elif user_approval is None and self.confirm_fn is not None:
            # Confirmação assíncrona com timeout
            loop = asyncio.get_running_loop()
            done_event = asyncio.Event()
            result = {"approved": False}

            def _on_confirm():
                result["approved"] = True
                loop.call_soon_threadsafe(done_event.set)

            try:
                self._confirm_gate(
                    "resume_after_emergency",
                    "Retomar execução de rotinas após parada de emergência",
                    "Confirmação manual obrigatória do operador",
                    _on_confirm,
                )
                await asyncio.wait_for(done_event.wait(), timeout=self.confirm_timeout_seconds)
                approved = result["approved"]
            except asyncio.TimeoutError:
                approved = False
            except Exception as exc:
                self.log_audit("RESUME_CONFIRM_ERROR", {"error": str(exc)})
                approved = False
        else:
            approved = False

        if not approved:
            self.log_audit("RESUME_AFTER_EMERGENCY_DENIED", {"reason": "Aprovação não concedida ou expirada."})
            raise RoutineSecurityError("Retomada de emergência negada: aprovação explícita do usuário não obtida.")

        if self.engine is not None:
            self.engine.resume_from_kill_switch()
        if self.scheduler is not None:
            self.scheduler.resume()

        self.log_audit("RESUME_AFTER_EMERGENCY_SUCCESS", {})
        return True

    # ── Telemetria e Status Somente Leitura (C8) ─────────────────────────────

    @property
    def status(self) -> HostStatus:
        """Retorna visão imutável do estado operacional do host."""
        if not self._enabled or self.engine is None or self.scheduler is None:
            return HostStatus(
                enabled=False,
                scheduler_state="DISABLED",
                is_killed=False,
                is_quarantined=False,
                session_connected=self._is_effective_session_connected(),
                active_routines_count=0,
            )

        sched_state = self.scheduler.state.value if hasattr(self.scheduler, "state") else "UNKNOWN"
        routines = self.engine.list_routines() if hasattr(self.engine, "list_routines") else []
        active_count = len([r for r in routines if getattr(r, "enabled", False)])

        return HostStatus(
            enabled=True,
            scheduler_state=sched_state,
            is_killed=bool(self.engine.is_killed),
            is_quarantined=bool(self.engine.is_quarantined),
            session_connected=self._is_effective_session_connected(),
            active_routines_count=active_count,
        )
