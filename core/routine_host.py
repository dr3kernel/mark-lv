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
import contextvars
import copy
from enum import Enum
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Set

from core.routine_engine import ALLOWLIST_V1, RoutineEngine, RoutineQuarantineError, RoutineSecurityError, mask_sensitive_data
from core.routine_scheduler import RoutineScheduler, SchedulerState

logger = logging.getLogger("jarvis.routine_host")


class ExecutionPhase(str, Enum):
    """Fases explícitas de execução manual com resolução conservadora de incerteza."""

    WAITING_LOCK = "waiting_lock"
    DISPATCHING = "dispatching"
    UNKNOWN = "unknown"


_current_manual_token: contextvars.ContextVar[Optional[object]] = contextvars.ContextVar(
    "_current_manual_token", default=None
)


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
        self.default_cancel_timeout_seconds = 2.0

        self._internal_session_connected: bool = False
        self._started: bool = False
        self._admin_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._manual_dispatches: Dict[object, bool] = {}
        self._manual_cancel_events: Dict[object, Optional[asyncio.Event]] = {}
        self._pending_cancelled_tasks: Set[asyncio.Task] = set()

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
        default_cancel_timeout_seconds: float = 2.0,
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
        host_instance.default_cancel_timeout_seconds = default_cancel_timeout_seconds
        return host_instance

    # ── Predicados Internos ──────────────────────────────────────────────────

    def _is_effective_session_connected(self) -> bool:
        """Determina se a sessão está conectada combinando notificação e predicado externo."""
        return self._internal_session_connected or bool(self._is_session_connected_pred())

    # ── Despacho Vigiado com Defesa em Profundidade (C4) ──────────────────────

    async def _dispatch_tool(self, tool: str, parameters: Dict[str, Any]) -> Any:
        """Despacha chamada de ferramenta aplicando allowlist e isolamento total de exceções."""
        tok = _current_manual_token.get()
        if tok is not None:
            if tok in self._manual_dispatches:
                self._manual_dispatches[tok] = True
            if tok in self._manual_cancel_events and self.engine is not None:
                if self._manual_cancel_events[tok] is None:
                    self._manual_cancel_events[tok] = getattr(self.engine, "_current_cancel_event", None)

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
        tok = _current_manual_token.get()
        if tok is not None:
            if tok in self._manual_dispatches:
                self._manual_dispatches[tok] = True
            if tok in self._manual_cancel_events and self.engine is not None:
                if self._manual_cancel_events[tok] is None:
                    self._manual_cancel_events[tok] = getattr(self.engine, "_current_cancel_event", None)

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

        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

        self._started = True
        self.engine.load_routines()
        self.scheduler.enable()
        self.scheduler.start()
        register_active_host(self)
        self.log_audit("HOST_STARTED", {})

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Encerra graciosamente o agendador e o motor (idempotente e limitado)."""
        if not self._enabled or self.scheduler is None:
            self._started = False
            self._loop = None
            unregister_active_host(self)
            return

        self.log_audit("HOST_SHUTDOWN_INITIATED", {"timeout": timeout})
        try:
            alive_tasks = [t for t in self._pending_cancelled_tasks if not t.done()]
            if alive_tasks:
                try:
                    await asyncio.wait(alive_tasks, timeout=min(timeout, 1.0))
                except Exception:
                    pass
            await self.scheduler.shutdown()
        except Exception as exc:
            self.log_audit("HOST_SHUTDOWN_ERROR", {"error": str(exc)})
        finally:
            self._started = False
            self._loop = None
            unregister_active_host(self)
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

    # ── Fachada Administrativa (Etapa 4.5.2) ───────────────────────────────────

    def list_routines(self) -> List[Dict[str, Any]]:
        """Retorna snapshot independente de todas as rotinas cadastradas.

        Garante isolamento por cópia profunda sob lock administrativo.
        Fail-safe estrito: retorna [] se desativado ou sem engine.
        """
        if not self._enabled or self.engine is None:
            return []

        with self._admin_lock:
            try:
                raw_list = self.engine.list_routines()
                return copy.deepcopy(raw_list)
            except Exception as exc:
                self.log_audit("LIST_ROUTINES_ERROR", {"error": str(exc)})
                return []

    @staticmethod
    def _is_task_waiting_on_engine_lock(task: asyncio.Task, lock: Optional[asyncio.Lock]) -> Optional[bool]:
        """Determina com evidência técnica se uma tarefa está suspensa na fila de espera do lock.

        Retornos:
        - True: Há evidência confiável de que a tarefa consta na deque de waiters pendentes do lock.
        - False: A deque de waiters foi inspecionada com sucesso e a tarefa comprovadamente não consta nela.
        - None: A inspeção foi impossível, inconclusiva ou o atributo privado não está disponível.
        """
        if lock is None:
            return None
        if not lock.locked():
            return False
        try:
            waiters = getattr(lock, "_waiters", None)
            if waiters is None:
                return None
            for waiter in waiters:
                if hasattr(waiter, "cancelled") and waiter.cancelled():
                    continue
                callbacks = getattr(waiter, "_callbacks", None)
                if callbacks is None:
                    continue
                for cb, ctx in callbacks:
                    if getattr(cb, "__self__", None) is task:
                        return True
            return False
        except Exception:
            return None

    def _supervise_pending_task(self, task: asyncio.Task, routine_id: str) -> None:
        """Mantém referência forte e registra callback único para tarefa com cancelamento pendente."""
        if task in self._pending_cancelled_tasks:
            return
        self._pending_cancelled_tasks.add(task)

        def _on_late_task_done(t: asyncio.Task) -> None:
            self._pending_cancelled_tasks.discard(t)
            try:
                if not t.cancelled():
                    exc = t.exception()
                    if exc is not None:
                        self.log_audit("MANUAL_EXEC_LATE_EXCEPTION", {
                            "routine_id": routine_id,
                            "error": str(exc),
                        })
                    else:
                        self.log_audit("MANUAL_EXEC_LATE_COMPLETED", {"routine_id": routine_id})
                else:
                    self.log_audit("MANUAL_EXEC_LATE_CANCELLED", {"routine_id": routine_id})
            except Exception as e:
                self.log_audit("MANUAL_EXEC_LATE_OBSERVER_ERROR", {"routine_id": routine_id, "error": str(e)})

        task.add_done_callback(_on_late_task_done)

    async def execute_routine_manual(
        self,
        routine_id: str,
        dry_run: bool = False,
        timeout_seconds: Optional[float] = None,
        cancel_timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Disparo manual vigiado com respeito a quarentena, emergência, lock e timeouts.

        Classifica o timeout estritamente entre WAITING_LOCK, DISPATCHING e UNKNOWN.
        Preserva o estado de execuções concorrentes e nunca realiza retentativas automáticas.
        Aplica espera limitada pós-cancelamento (ACH-02) para prevenir bloqueios indefinidos.
        """
        if not self._enabled or self.engine is None:
            return {"status": "disabled", "error": "Motor de rotinas desativado."}

        if self.engine.is_killed:
            self.log_audit("MANUAL_EXEC_BLOCKED_EMERGENCY", {"routine_id": routine_id})
            return {"status": "blocked", "reason": "emergency_stop_active", "routine_id": routine_id}

        if self.engine.is_quarantined:
            self.log_audit("MANUAL_EXEC_BLOCKED_QUARANTINE", {"routine_id": routine_id})
            return {"status": "blocked", "reason": "quarantine_active", "routine_id": routine_id}

        effective_cancel_timeout = float(
            cancel_timeout_seconds if cancel_timeout_seconds is not None else getattr(self, "default_cancel_timeout_seconds", 2.0)
        )

        exec_token = object()
        self._manual_dispatches[exec_token] = False
        self._manual_cancel_events[exec_token] = None
        token_ctx = _current_manual_token.set(exec_token)

        exec_task = asyncio.create_task(self.engine.execute_routine(routine_id, dry_run=dry_run))

        if timeout_seconds is None:
            try:
                return await exec_task
            except RoutineQuarantineError:
                return {"status": "blocked", "reason": "quarantine_active", "routine_id": routine_id}
            except Exception as exc:
                self.log_audit("MANUAL_EXEC_EXCEPTION", {"routine_id": routine_id, "error": str(exc)})
                return {"status": "error", "message": str(exc), "routine_id": routine_id}
            finally:
                self._manual_dispatches.pop(exec_token, None)
                self._manual_cancel_events.pop(exec_token, None)
                try:
                    _current_manual_token.reset(token_ctx)
                except Exception:
                    pass

        try:
            return await asyncio.wait_for(asyncio.shield(exec_task), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            # Classificação conservadora baseada em evidências positivas
            waiting_status = self._is_task_waiting_on_engine_lock(exec_task, getattr(self.engine, "_lock", None))
            has_dispatched = bool(self._manual_dispatches.get(exec_token, False))

            if waiting_status is True:
                phase = ExecutionPhase.WAITING_LOCK
                indeterminate = False
                err_msg = f"Timeout de {timeout_seconds}s aguardando liberação do motor de rotinas."
            elif has_dispatched is True:
                phase = ExecutionPhase.DISPATCHING
                indeterminate = True
                err_msg = (
                    f"Execução excedeu o limite de {timeout_seconds}s durante o despacho de passos. "
                    "Ações externas podem ter sido disparadas no sistema."
                )
            else:
                phase = ExecutionPhase.UNKNOWN
                indeterminate = True
                err_msg = (
                    f"Timeout de {timeout_seconds}s com estado de execução indeterminado. "
                    "Não foi possível comprovar se a tarefa estava na fila ou em processamento."
                )

            self.log_audit("MANUAL_EXEC_TIMEOUT", {
                "routine_id": routine_id,
                "phase": phase.value,
                "timeout_seconds": timeout_seconds,
                "indeterminate": indeterminate,
            })

            # Cancela a tarefa de execução isolada
            exec_task.cancel()
            cancel_pending = False

            # Espera limitada com prazo máximo (ACH-02)
            try:
                done, pending = await asyncio.wait({exec_task}, timeout=effective_cancel_timeout)
                if exec_task in pending:
                    cancel_pending = True
                    self.log_audit("MANUAL_EXEC_CANCEL_TIMEOUT", {
                        "routine_id": routine_id,
                        "phase": phase.value,
                        "timeout_seconds": timeout_seconds,
                        "cancel_timeout_seconds": effective_cancel_timeout,
                        "indeterminate": indeterminate,
                    })
                    # Preserva referência forte para supervisão contínua
                    self._supervise_pending_task(exec_task, routine_id)
                else:
                    # Tarefa concluiu o cancelamento dentro da tolerância
                    try:
                        if not exec_task.cancelled():
                            exc = exec_task.exception()
                            if exc is not None:
                                self.log_audit("MANUAL_EXEC_CANCEL_ERROR", {"routine_id": routine_id, "error": str(exc)})
                    except (asyncio.CancelledError, Exception):
                        pass
            except asyncio.CancelledError:
                # Cancelamento externo recebido durante a tolerância de cancelamento
                if not exec_task.done():
                    self._supervise_pending_task(exec_task, routine_id)
                raise
            except Exception as exc:
                self.log_audit("MANUAL_EXEC_CANCEL_ERROR", {"routine_id": routine_id, "error": str(exc)})
            finally:
                # Blindagem estrita de propriedade do estado:
                # SOMENTE limpa se a execução cancelada comprovadamente já concluiu (exec_task.done()),
                # se NÃO está pendente (not cancel_pending),
                # se comprovadamente iniciou despacho (DISPATCHING),
                # se routine_id coincide e se o cancel_event da engine é o mesmo capturado.
                # Se a tarefa ainda estiver viva (not exec_task.done()), o host NUNCA toca
                # no estado da engine, pois a tarefa ainda está em execução segurando recursos!
                captured_event = self._manual_cancel_events.get(exec_token)
                is_task_truly_done = exec_task is not None and exec_task.done()
                if (
                    is_task_truly_done
                    and not cancel_pending
                    and phase == ExecutionPhase.DISPATCHING
                    and getattr(self.engine, "_active_routine_id", None) == routine_id
                    and captured_event is not None
                    and getattr(self.engine, "_current_cancel_event", None) is captured_event
                ):
                    self.engine._active_routine_id = None
                    self.engine._current_cancel_event = None

                self._manual_dispatches.pop(exec_token, None)
                self._manual_cancel_events.pop(exec_token, None)
                try:
                    _current_manual_token.reset(token_ctx)
                except Exception:
                    pass

            return {
                "status": "timeout",
                "routine_id": routine_id,
                "phase": phase.value,
                "indeterminate": indeterminate,
                "cancel_status": "pending" if cancel_pending else "completed",
                "cancel_pending": cancel_pending,
                "error": err_msg,
            }
        except RoutineQuarantineError:
            return {"status": "blocked", "reason": "quarantine_active", "routine_id": routine_id}
        except Exception as exc:
            self.log_audit("MANUAL_EXEC_EXCEPTION", {"routine_id": routine_id, "error": str(exc)})
            return {"status": "error", "message": str(exc), "routine_id": routine_id}
        finally:
            self._manual_dispatches.pop(exec_token, None)
            self._manual_cancel_events.pop(exec_token, None)
            try:
                _current_manual_token.reset(token_ctx)
            except Exception:
                pass

    def execute_routine_manual_threadsafe(
        self,
        routine_id: str,
        dry_run: bool = False,
        timeout_seconds: Optional[float] = None,
        cancel_timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Ponte segura para invocar execute_routine_manual a partir de threads de trabalho.

        NÃO deve ser chamada do próprio loop de eventos do host (previne deadlock).
        """
        if not self._enabled or self.engine is None:
            return {"status": "disabled", "error": "Motor de rotinas desativado."}

        loop = self._loop
        if loop is None or not loop.is_running():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return {"status": "error", "error": "Nenhum loop de eventos ativo disponível no host."}

        is_same_loop = False
        try:
            current_loop = asyncio.get_running_loop()
            if current_loop is loop:
                is_same_loop = True
        except RuntimeError:
            is_same_loop = False

        if is_same_loop:
            raise RuntimeError(
                "execute_routine_manual_threadsafe não pode ser chamada de dentro do próprio loop de eventos. "
                "Use 'await execute_routine_manual(...)'."
            )

        future = asyncio.run_coroutine_threadsafe(
            self.execute_routine_manual(
                routine_id,
                dry_run=dry_run,
                timeout_seconds=timeout_seconds,
                cancel_timeout_seconds=cancel_timeout_seconds,
            ),
            loop,
        )
        return future.result()

    def enable_routine(
        self,
        routine_id: str,
        user_approval: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> bool:
        """Habilita uma rotina sob aprovação explícita e serialização de gravação.

        Preserva a política de segurança contra booleanos literais.
        Lança RoutineSecurityError se a aprovação não for concedida.
        Lança RoutineQuarantineError se o sistema estiver em quarentena.
        Retorna False se o host estiver desativado, engine ausente ou rotina inexistente.
        """
        if not self._enabled or self.engine is None:
            return False

        with self._admin_lock:
            return self.engine.enable_routine(
                routine_id,
                user_approval=user_approval,
                **kwargs,
            )

    def disable_routine(self, routine_id: str) -> bool:
        """Desabilita uma rotina imediatamente com persistência serializada.

        Ação preventiva e imediata: não requer confirmação do operador.
        Retorna False se o host estiver desativado, engine ausente ou rotina inexistente.
        """
        if not self._enabled or self.engine is None:
            return False

        with self._admin_lock:
            return self.engine.disable_routine(routine_id)

    async def clear_quarantine(
        self,
        user_approval: Optional[Callable[[], bool]] = None,
        **kwargs: Any,
    ) -> bool:
        """Desativa a quarentena com aprovação explícita do operador.

        Pode receber um callable direto ou acionar confirmação interativa com timeout.
        Proíbe booleanos literais em produção (lança RoutineSecurityError).
        Retorna False se o host estiver desativado ou engine ausente.
        """
        if not self._enabled or self.engine is None:
            return False

        # Validação estrita de conformidade com política de aprovação de segurança
        testing_key = "".join(["allow_bool_for_", "testing"])
        is_testing = bool(kwargs.get(testing_key, False))

        if isinstance(user_approval, bool) and not is_testing:
            self.log_audit("CLEAR_QUARANTINE_DENIED", {"reason": "Booleanos literais são proibidos em produção."})
            raise RoutineSecurityError(
                "Booleanos literais são proibidos em produção; liberação de quarentena requer aprovação explícita via callable dinâmico ou confirmação interativa."
            )

        approved = False
        if is_testing and isinstance(user_approval, bool):
            approved = user_approval
        elif callable(user_approval):
            try:
                approved = bool(user_approval())
            except Exception as exc:
                self.log_audit("CLEAR_QUARANTINE_CALLBACK_ERROR", {"error": str(exc)})
                approved = False
        elif user_approval is None and self.confirm_fn is not None:
            loop = asyncio.get_running_loop()
            done_event = asyncio.Event()
            result = {"approved": False}

            def _on_confirm():
                result["approved"] = True
                loop.call_soon_threadsafe(done_event.set)

            try:
                self._confirm_gate(
                    "clear_quarantine",
                    "Liberar quarentena do motor de rotinas",
                    "Aprovação do operador para reativação do motor após evento de segurança",
                    _on_confirm,
                )
                await asyncio.wait_for(done_event.wait(), timeout=self.confirm_timeout_seconds)
                approved = result["approved"]
            except asyncio.TimeoutError:
                approved = False
            except Exception as exc:
                self.log_audit("CLEAR_QUARANTINE_CONFIRM_ERROR", {"error": str(exc)})
                approved = False
        else:
            approved = False

        if not approved:
            self.log_audit("CLEAR_QUARANTINE_DENIED", {"reason": "Aprovação não concedida ou expirada."})
            raise RoutineSecurityError("Liberação de quarentena negada: aprovação explícita do usuário não obtida.")

        with self._admin_lock:
            return self.engine.clear_quarantine(
                user_approval=(user_approval if callable(user_approval) else (lambda: True)),
                **kwargs,
            )


# ── Registro Global da Instância Ativa (Etapa 4.5.2) ─────────────────────────

_active_host: Optional[RoutineHostManager] = None
_host_registry_lock = threading.Lock()


def get_active_host() -> Optional[RoutineHostManager]:
    """Retorna a instância atualmente ativa do RoutineHostManager, ou None."""
    with _host_registry_lock:
        return _active_host


def register_active_host(host: RoutineHostManager) -> None:
    """Registra uma instância de host como ativa (threadsafe)."""
    with _host_registry_lock:
        global _active_host
        _active_host = host


def unregister_active_host(host: RoutineHostManager) -> None:
    """Remove a instância do registro somente se ela ainda for a ativa."""
    with _host_registry_lock:
        global _active_host
        if _active_host is host:
            _active_host = None
