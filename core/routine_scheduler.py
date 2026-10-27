"""
core/routine_scheduler.py — Agendador Assíncrono do Motor de Rotinas (Etapa 4.2)

Componente isolado de supervisão temporal e ciclo de vida de rotinas periódicas.
Consome exclusivamente a API real do RoutineEngine via injeção de dependências:
- engine: RoutineEngine
- clock: relógio civil injetado (default: datetime.now)
- monotonic_clock: relógio monotônico injetado (default: time.monotonic)
- sleep_fn: função assíncrona de sleep injetada (default: asyncio.sleep)
- audit_logger: callable de registro de auditoria mascarada

Regras Absolutas:
- Não importa main, ui, PyQt6 nem executa código arbitrário (eval/exec/subprocess/shell).
- Sem dependência de rede, áudio ou tempo real nos testes.
- Desligado por padrão: start() só executa após enable() explícito.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from enum import Enum
import json
import logging
import math
import time
from typing import Any, Callable, Dict, List, Optional, Set

from core.routine_engine import RoutineEngine, mask_sensitive_data

logger = logging.getLogger("jarvis.routines.scheduler")


class SchedulerState(str, Enum):
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    SHUTDOWN = "shutdown"


class RoutineScheduler:
    """Supervisor assíncrono isolado para execução periódica e temporal de rotinas."""

    def __init__(
        self,
        engine: RoutineEngine,
        clock: Optional[Callable[[], datetime]] = None,
        monotonic_clock: Optional[Callable[[], float]] = None,
        sleep_fn: Optional[Callable[[float], Any]] = None,
        audit_logger: Optional[Callable[[str], None]] = None,
        check_interval_seconds: float = 1.0,
        max_queue_size: int = 5,
        consecutive_failure_threshold: int = 5,
        shutdown_timeout_seconds: float = 5.0,
        cancel_timeout_seconds: float = 2.0,
        routine_timeout_seconds: Optional[float] = None,
        deferral_expiration_seconds: float = 120.0,
        boot_deferral_expiration_seconds: float = 300.0,
    ):
        self.engine = engine
        self.clock = clock or datetime.now
        self.monotonic_clock = monotonic_clock or time.monotonic
        self.sleep_fn = sleep_fn or asyncio.sleep
        self.audit_logger = audit_logger or (lambda msg: logger.info(msg))
        self.check_interval_seconds = check_interval_seconds
        self.max_queue_size = max_queue_size
        self.consecutive_failure_threshold = consecutive_failure_threshold
        self.shutdown_timeout_seconds = shutdown_timeout_seconds
        self.cancel_timeout_seconds = cancel_timeout_seconds

        # ACH-05-B: Validação estrita de routine_timeout_seconds
        if routine_timeout_seconds is not None:
            if isinstance(routine_timeout_seconds, bool) or not isinstance(routine_timeout_seconds, (int, float)):
                raise ValueError(
                    f"routine_timeout_seconds deve ser um número positivo ou None, obtido: {routine_timeout_seconds!r}"
                )
            if math.isnan(routine_timeout_seconds) or math.isinf(routine_timeout_seconds) or routine_timeout_seconds <= 0:
                raise ValueError(
                    f"routine_timeout_seconds deve ser finito e estritamente positivo (> 0), obtido: {routine_timeout_seconds!r}"
                )
            self.routine_timeout_seconds: Optional[float] = float(routine_timeout_seconds)
        else:
            self.routine_timeout_seconds = None

        self.deferral_expiration_seconds = deferral_expiration_seconds
        self.boot_deferral_expiration_seconds = boot_deferral_expiration_seconds

        # B5: Desligado por padrão
        self._enabled: bool = False
        self._state: SchedulerState = SchedulerState.STOPPED
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=max_queue_size)
        self._loop_task: Optional[asyncio.Task] = None
        self._running_task: Optional[asyncio.Task] = None
        self._running_routine_id: Optional[str] = None
        self._pending_cancelled_tasks: Set[asyncio.Task] = set()
        self._consecutive_failures: int = 0
        self._pending_ids_in_queue: Set[str] = set()

        # Rastreamento de adiamentos (B2)
        # routine_id -> {"slot": str, "first_deferred_mono": float, "type": str}
        self._deferred_tracker: Dict[str, Dict[str, Any]] = {}

    def _has_active_tasks(self) -> bool:
        """Indica se há rotina agendada em execução ativa ou com cancelamento pendente."""
        if self._running_task is not None and not self._running_task.done():
            return True
        for t in list(self._pending_cancelled_tasks):
            if not t.done():
                return True
        return False

    def _supervise_pending_task(self, task: asyncio.Task, routine_id: str) -> None:
        """Mantém referência forte e registra callback único para tarefa do scheduler com cancelamento pendente."""
        if task in self._pending_cancelled_tasks:
            return
        self._pending_cancelled_tasks.add(task)

        def _on_late_task_done(t: asyncio.Task) -> None:
            self._pending_cancelled_tasks.discard(t)
            try:
                if not t.cancelled():
                    exc = t.exception()
                    if exc is not None:
                        self.log_audit("SCHEDULER_LATE_EXCEPTION", {
                            "id": routine_id,
                            "error": str(exc),
                        })
                        self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                            "id": routine_id,
                            "status": "failed",
                            "event": "late_task_exception",
                            "error": str(exc),
                        })
                    else:
                        self.log_audit("SCHEDULER_LATE_COMPLETED", {"id": routine_id})
                        self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                            "id": routine_id,
                            "status": "executed",
                            "event": "late_task_completed",
                        })
                else:
                    self.log_audit("SCHEDULER_LATE_CANCELLED", {"id": routine_id})
                    self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                        "id": routine_id,
                        "status": "cancelled",
                        "event": "late_task_cancelled",
                    })
            except Exception as e:
                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": routine_id,
                    "status": "failed",
                    "event": "late_observer_error",
                    "error": str(e),
                })

        task.add_done_callback(_on_late_task_done)

    # ── Auditoria Mascarada ──────────────────────────────────────────────────

    def log_audit(self, event_type: str, details: Dict[str, Any]) -> None:
        """Registra eventos do scheduler aplicando mascaramento estrito de segurança."""
        safe_details = mask_sensitive_data(details)
        msg = f"[SCHEDULER_AUDIT] event={event_type} | {json.dumps(safe_details, ensure_ascii=False)}"
        self.audit_logger(msg)

    # ── Estado e Habilitação (Decisão B5) ────────────────────────────────────

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def enable(self) -> None:
        """Habilitação explícita exigida pelo host para permitir operação (B5)."""
        self._enabled = True
        self.log_audit("SCHEDULER_ENABLED", {})

    def disable(self) -> None:
        """Desativa o agendador."""
        self._enabled = False
        self.log_audit("SCHEDULER_DISABLED", {})

    @property
    def state(self) -> SchedulerState:
        return self._state

    @property
    def is_running(self) -> bool:
        return self._state == SchedulerState.RUNNING

    @property
    def is_paused(self) -> bool:
        return self._state == SchedulerState.PAUSED

    @property
    def is_shutdown(self) -> bool:
        return self._state == SchedulerState.SHUTDOWN

    # ── Ciclo de Vida (Decisão B8) ───────────────────────────────────────────

    def start(self) -> bool:
        """Inicia o loop assíncrono. Retorna False se o agendador estiver desabilitado (B5)."""
        if not self._enabled:
            self.log_audit("START_IGNORED_DISABLED", {"reason": "Scheduler is disabled by default (B5). Call enable() first."})
            return False

        if self._state == SchedulerState.SHUTDOWN:
            self.log_audit("START_REJECTED_SHUTDOWN", {"reason": "Scheduler has been shut down."})
            return False

        if self._state == SchedulerState.RUNNING:
            return True

        self._state = SchedulerState.RUNNING
        self._consecutive_failures = 0
        self._loop_task = asyncio.create_task(self._run_loop())
        self.log_audit("SCHEDULER_STARTED", {})
        return True

    def pause(self) -> None:
        """Pausa o agendamento sem cancelar tarefas ativas."""
        if self._state == SchedulerState.RUNNING:
            self._state = SchedulerState.PAUSED
            self.log_audit("SCHEDULER_PAUSED", {})

    def resume(self) -> None:
        """Retoma o agendamento após pausa."""
        if self._state == SchedulerState.PAUSED:
            self._state = SchedulerState.RUNNING
            self._consecutive_failures = 0
            self.log_audit("SCHEDULER_RESUMED", {})

    async def stop(self) -> None:
        """Interrompe o loop do agendador e solicita cancelamento da rotina ativa sem travar."""
        if self._state in (SchedulerState.STOPPED, SchedulerState.SHUTDOWN):
            return

        self._state = SchedulerState.STOPPED
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

        if self._running_task and not self._running_task.done():
            running_id = self._running_routine_id or "unknown"
            self._running_task.cancel()
            try:
                done, pending = await asyncio.wait(
                    {self._running_task}, timeout=self.cancel_timeout_seconds
                )
                if self._running_task in pending:
                    self.log_audit("SCHEDULER_STOP_CANCEL_TIMEOUT", {
                        "id": running_id,
                        "cancel_timeout_seconds": self.cancel_timeout_seconds,
                    })
                    self._supervise_pending_task(self._running_task, running_id)
                else:
                    try:
                        if not self._running_task.cancelled():
                            exc = self._running_task.exception()
                            if exc is not None:
                                self.log_audit("SCHEDULER_STOP_TASK_ERROR", {"id": running_id, "error": str(exc)})
                    except (asyncio.CancelledError, Exception):
                        pass
            except asyncio.CancelledError:
                if not self._running_task.done():
                    self._supervise_pending_task(self._running_task, running_id)
                raise
            except Exception as exc:
                self.log_audit("SCHEDULER_STOP_TASK_ERROR", {"id": running_id, "error": str(exc)})
            finally:
                if self._running_task is not None and not self._running_task.done():
                    self._supervise_pending_task(self._running_task, running_id)
                self._running_task = None
                self._running_routine_id = None

        self.log_audit("SCHEDULER_STOPPED", {})

    async def shutdown(self) -> None:
        """Encerramento completo cooperativo com timeout de segurança e supervisão (B8, ACH-05-A/D)."""
        if self._state == SchedulerState.SHUTDOWN:
            return

        self._state = SchedulerState.SHUTDOWN
        self.log_audit("SCHEDULER_SHUTDOWN_START", {})

        # 1. Cancela o loop principal
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

        # 2. Descarte auditado de itens restantes na fila (B6)
        while not self._queue.empty():
            try:
                qid = self._queue.get_nowait()
                self._pending_ids_in_queue.discard(qid)
                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": qid,
                    "status": "cancelled",
                    "reason": "shutdown_purged_from_queue",
                })
            except asyncio.QueueEmpty:
                break

        # 3. Interrupção cooperativa da rotina em execução
        if self._running_task and not self._running_task.done():
            running_id = self._running_routine_id or "unknown"
            # Aciona stop_all do engine para sinalizar cancelamento cooperativo aos passos
            try:
                self.engine.stop_all(reason="scheduler_shutdown")
            except Exception as e:
                self.log_audit("SHUTDOWN_ENGINE_STOP_ALL_ERROR", {"error": str(e)})

            # Aguarda a tarefa terminar com timeout
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._running_task),
                    timeout=self.shutdown_timeout_seconds,
                )
            except asyncio.TimeoutError:
                self.log_audit("SHUTDOWN_TIMEOUT_FORCE_CANCEL", {
                    "timeout_seconds": self.shutdown_timeout_seconds,
                })
                self._running_task.cancel()
                try:
                    done, pending = await asyncio.wait(
                        {self._running_task}, timeout=self.cancel_timeout_seconds
                    )
                    if self._running_task in pending:
                        self.log_audit("SHUTDOWN_CANCEL_TIMEOUT", {
                            "id": running_id,
                            "cancel_timeout_seconds": self.cancel_timeout_seconds,
                        })
                        self._supervise_pending_task(self._running_task, running_id)
                    else:
                        try:
                            if not self._running_task.cancelled():
                                exc = self._running_task.exception()
                                if exc is not None:
                                    self.log_audit("SHUTDOWN_TASK_ERROR", {"error": str(exc)})
                        except (asyncio.CancelledError, Exception):
                            pass
                except asyncio.CancelledError:
                    if not self._running_task.done():
                        self._supervise_pending_task(self._running_task, running_id)
                    raise
                except Exception as exc:
                    self.log_audit("SHUTDOWN_TASK_ERROR", {"error": str(exc)})
            except asyncio.CancelledError:
                if not self._running_task.done():
                    self._supervise_pending_task(self._running_task, running_id)
                raise
            except Exception as e:
                self.log_audit("SHUTDOWN_TASK_ERROR", {"error": str(e)})
            finally:
                if self._running_task is not None and not self._running_task.done():
                    self._supervise_pending_task(self._running_task, running_id)
                self._running_task = None
                self._running_routine_id = None

        # 4. Concede espera limitada para tarefas ainda ativas sob supervisão
        alive_pending = [t for t in self._pending_cancelled_tasks if not t.done()]
        if alive_pending:
            try:
                await asyncio.wait(alive_pending, timeout=min(self.cancel_timeout_seconds, 1.0))
            except Exception:
                pass

        self.log_audit("SCHEDULER_SHUTDOWN_COMPLETE", {})

    def _check_deferrals(self, now_civil: datetime) -> None:
        """Rastreia rotinas adiadas por ocupação e expira se exceder o limite (Decisão B2)."""
        host_busy = False
        try:
            host_busy = bool(self.engine.is_speech_in_progress() or self.engine.is_tool_in_flight())
        except Exception:
            host_busy = False

        mono_now = self.monotonic_clock()

        if host_busy:
            try:
                routines = self.engine.list_routines()
            except Exception:
                routines = []

            for r in routines:
                if not r.get("enabled", False):
                    continue
                r_id = r.get("id", "")
                trigger = r.get("trigger", {})
                t_type = trigger.get("type", "")

                if t_type == "schedule":
                    time_str = trigger.get("time", "")
                    if time_str:
                        try:
                            th, tm = map(int, time_str.split(":"))
                            if now_civil.hour == th and now_civil.minute == tm:
                                slot = now_civil.strftime("%Y-%m-%d_%H:%M")
                                if r_id not in self._deferred_tracker:
                                    self._deferred_tracker[r_id] = {
                                        "slot": slot,
                                        "first_deferred_mono": mono_now,
                                        "type": "schedule",
                                    }
                        except Exception:
                            pass

        expired_ids = []
        for r_id, meta in list(self._deferred_tracker.items()):
            elapsed = mono_now - meta["first_deferred_mono"]
            limit = (
                self.boot_deferral_expiration_seconds
                if meta["type"] == "boot"
                else self.deferral_expiration_seconds
            )
            if elapsed > limit:
                expired_ids.append(r_id)
                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": r_id,
                    "status": "deferred_expired",
                    "event": "deferred_expired",
                    "elapsed_seconds": elapsed,
                    "slot": meta.get("slot"),
                })

        for eid in expired_ids:
            self._deferred_tracker.pop(eid, None)

    def _is_engine_blocked(self) -> bool:
        """Verifica se o motor de rotinas está bloqueado com falha segura (Decisão B7 e H3).
        
        Se a propriedade is_killed ou is_quarantined não existir ou levantar exceção,
        trata o motor como bloqueado (fail-closed), registra a auditoria com o evento
        'engine_contract_violation' e não dispara rotinas (sem derrubar o loop).
        """
        try:
            if not hasattr(self.engine, "is_killed") or not hasattr(self.engine, "is_quarantined"):
                self.log_audit("ROUTINE_ENGINE_CONTRACT_VIOLATION", {
                    "event": "engine_contract_violation",
                    "reason": "Engine não implementa as propriedades públicas 'is_killed' ou 'is_quarantined'.",
                })
                return True

            is_killed = bool(self.engine.is_killed)
            is_quarantined = bool(self.engine.is_quarantined)
            return is_killed or is_quarantined
        except Exception as exc:
            self.log_audit("ROUTINE_ENGINE_CONTRACT_VIOLATION", {
                "event": "engine_contract_violation",
                "error": str(exc),
            })
            return True

    # ── Loop Principal e Processamento (Decisões B1, B2, B4, B7, B9, H3) ─────

    async def _run_loop(self) -> None:
        """Loop contínuo de verificação temporal e despacho supervisionado."""
        try:
            while self._state in (SchedulerState.RUNNING, SchedulerState.PAUSED):
                if self._state == SchedulerState.PAUSED:
                    await self.sleep_fn(self.check_interval_seconds)
                    continue

                # Decisão B7 e H3: Verificação de Kill Switch e Quarentena com fail-closed
                if self._is_engine_blocked():
                    # Nenhum disparo enquanto bloqueado; purga a fila pendente
                    if not self._queue.empty():
                        while not self._queue.empty():
                            try:
                                bid = self._queue.get_nowait()
                                self._pending_ids_in_queue.discard(bid)
                                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                                    "id": bid,
                                    "status": "cancelled",
                                    "reason": "kill_switch_or_quarantine_active",
                                })
                            except asyncio.QueueEmpty:
                                break
                    await self.sleep_fn(self.check_interval_seconds)
                    continue

                # 1. Executa tick síncrono no thread do loop (Decisão B1)
                try:
                    now_civil = self.clock()
                    self._check_deferrals(now_civil)
                    eligible_ids = self.engine.tick(now_civil)
                except Exception as e:
                    self._consecutive_failures += 1
                    self.log_audit("TICK_ERROR", {
                        "error": str(e),
                        "consecutive": self._consecutive_failures,
                    })
                    if self._consecutive_failures >= self.consecutive_failure_threshold:
                        self.pause()
                        self.log_audit("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES", {
                            "failures": self._consecutive_failures,
                        })
                    await self.sleep_fn(self.check_interval_seconds)
                    continue

                # 2. Enfileiramento com controle de overflow (Decisão B4 e B6)
                for r_id in eligible_ids:
                    self._deferred_tracker.pop(r_id, None)
                    if r_id in self._pending_ids_in_queue:
                        # Já aguardando na fila; ignora duplicação no mesmo ciclo
                        continue

                    if self._queue.qsize() < self.max_queue_size:
                        try:
                            self._queue.put_nowait(r_id)
                            self._pending_ids_in_queue.add(r_id)
                            self.log_audit("ROUTINE_QUEUED", {
                                "id": r_id,
                                "queue_size": self._queue.qsize(),
                            })
                        except asyncio.QueueFull:
                            # B4 & B6: Descarte com desfecho terminal registrado
                            self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                                "id": r_id,
                                "status": "dropped_overflow",
                                "event": "queue_overflow_drop",
                                "maxsize": self.max_queue_size,
                            })
                    else:
                        # B4 & B6: Descarte com desfecho terminal registrado
                        self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                            "id": r_id,
                            "status": "dropped_overflow",
                            "event": "queue_overflow_drop",
                            "maxsize": self.max_queue_size,
                        })

                # 3. Despacho supervisionado: exatamente uma rotina por vez (B4, ACH-05-A/C/D)
                if not self._has_active_tasks():
                    if not self._queue.empty():
                        try:
                            next_id = self._queue.get_nowait()
                            self._pending_ids_in_queue.discard(next_id)
                            self._running_routine_id = next_id
                            self._running_task = asyncio.create_task(
                                self._execute_supervised(next_id)
                            )
                        except asyncio.QueueEmpty:
                            pass

                await self.sleep_fn(self.check_interval_seconds)

        except asyncio.CancelledError:
            # Propagação limpa de cancelamento assíncrono
            raise

    async def _execute_supervised(self, routine_id: str) -> None:
        """Executa uma rotina individual isolando falhas e registrando o desfecho terminal (B6, B9, H3 e ACH-05-B)."""
        # Checagem preventiva adicional de segurança imediatamente antes do despacho (H3)
        if self._is_engine_blocked():
            self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                "id": routine_id,
                "status": "cancelled",
                "reason": "kill_switch_or_quarantine_before_dispatch",
            })
            return

        if self.routine_timeout_seconds is None:
            # Comportamento padrão preservado: sem timeout global delimitador
            try:
                report = await self.engine.execute_routine(routine_id)
                status = report.get("status", "unknown")

                if status == "completed":
                    terminal_status = "executed"
                elif status == "cancelled":
                    terminal_status = "cancelled"
                else:
                    terminal_status = "failed"

                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": routine_id,
                    "status": terminal_status,
                    "report": report,
                })
                self._consecutive_failures = 0

            except asyncio.CancelledError:
                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": routine_id,
                    "status": "cancelled",
                    "reason": "routine_task_cancelled",
                })
                raise

            except Exception as e:
                self._consecutive_failures += 1
                self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                    "id": routine_id,
                    "status": "failed",
                    "error": str(e),
                    "consecutive": self._consecutive_failures,
                })
                if self._consecutive_failures >= self.consecutive_failure_threshold:
                    self.pause()
                    self.log_audit("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES", {
                        "failures": self._consecutive_failures,
                    })
            finally:
                if self._running_routine_id == routine_id:
                    self._running_routine_id = None
            return

        # ACH-05-B: Timeout global ativado para rotina agendada
        routine_task: Optional[asyncio.Task] = None
        try:
            routine_task = asyncio.create_task(self.engine.execute_routine(routine_id))
            done, pending = await asyncio.wait(
                {routine_task}, timeout=self.routine_timeout_seconds
            )

            if routine_task in pending:
                # Verificação defensiva de borda: rotina concluiu na borda exata antes do cancelamento
                if routine_task.done():
                    if routine_task.cancelled():
                        raise asyncio.CancelledError()
                    exc = routine_task.exception()
                    if exc is not None:
                        raise exc
                    report = routine_task.result()
                else:
                    # Timeout excedido
                    self.log_audit("SCHEDULER_ROUTINE_TIMEOUT", {
                        "id": routine_id,
                        "timeout_seconds": self.routine_timeout_seconds,
                    })
                    # Solicita cancelamento da tarefa interna (sem acionar engine.stop_all)
                    routine_task.cancel()
                    # Aguarda janela delimitada de tolerância de cancelamento
                    done_c, pending_c = await asyncio.wait(
                        {routine_task}, timeout=self.cancel_timeout_seconds
                    )
                    if routine_task in pending_c or not routine_task.done():
                        # Tarefa não cooperativa: transfere para supervisão
                        self._supervise_pending_task(routine_task, routine_id)
                    else:
                        try:
                            if not routine_task.cancelled():
                                _ = routine_task.exception()
                        except (asyncio.CancelledError, Exception):
                            pass

                    self._consecutive_failures += 1
                    self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                        "id": routine_id,
                        "status": "failed",
                        "event": "routine_execution_timeout",
                        "error": f"Routine execution timed out after {self.routine_timeout_seconds}s",
                        "consecutive": self._consecutive_failures,
                    })
                    if self._consecutive_failures >= self.consecutive_failure_threshold:
                        self.pause()
                        self.log_audit("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES", {
                            "failures": self._consecutive_failures,
                        })
                    return
            else:
                if routine_task.cancelled():
                    raise asyncio.CancelledError()
                exc = routine_task.exception()
                if exc is not None:
                    raise exc
                report = routine_task.result()

            status = report.get("status", "unknown")
            if status == "completed":
                terminal_status = "executed"
            elif status == "cancelled":
                terminal_status = "cancelled"
            else:
                terminal_status = "failed"

            self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                "id": routine_id,
                "status": terminal_status,
                "report": report,
            })
            self._consecutive_failures = 0

        except asyncio.CancelledError:
            if routine_task is not None and not routine_task.done():
                routine_task.cancel()
                self._supervise_pending_task(routine_task, routine_id)

            self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                "id": routine_id,
                "status": "cancelled",
                "reason": "routine_task_cancelled",
            })
            raise

        except Exception as e:
            self._consecutive_failures += 1
            self.log_audit("ROUTINE_TERMINAL_OUTCOME", {
                "id": routine_id,
                "status": "failed",
                "error": str(e),
                "consecutive": self._consecutive_failures,
            })
            if self._consecutive_failures >= self.consecutive_failure_threshold:
                self.pause()
                self.log_audit("SCHEDULER_AUTO_PAUSED_CONSECUTIVE_FAILURES", {
                    "failures": self._consecutive_failures,
                })
        finally:
            if self._running_routine_id == routine_id:
                self._running_routine_id = None
