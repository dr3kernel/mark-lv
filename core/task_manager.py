"""
core/task_manager.py — Central task manager and emergency cancellation system.

WHY THIS EXISTS
    Autonomous tasks (multi-step computer control, typing long text, filling forms,
    web automation) must be cleanly cancellable in real time.
    When a user says "Jarvis, pare", hits the emergency UI button, or presses the
    global emergency hotkey, execution must halt immediately:
    - Interrupt in-flight typing
    - Block any pending steps
    - Refuse subsequent keyboard/mouse/browser/messaging actions
    - Mark the task state as cancelled

STATES
    pendente (pending) -> executando (running) -> concluída (completed)
                                               -> cancelada (cancelled)
                                               -> revertida (reverted)
                                               -> parcial (partial)
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Any


class TaskState(str, Enum):
    PENDING = "pendente"
    RUNNING = "executando"
    COMPLETED = "concluída"
    CANCELLED = "cancelada"
    REVERTED = "revertida"
    PARTIAL = "parcial"


class TaskCancelledError(Exception):
    """Raised when an operation is cancelled or attempted while cancellation is active."""
    pass


@dataclass
class TaskStep:
    name: str
    status: str = "pendente"  # "pendente", "executando", "concluída", "cancelada", "falhou"
    started_at: float = 0.0
    finished_at: float = 0.0
    error: str = ""
    result: str = ""

    def start(self) -> None:
        self.status = "executando"
        self.started_at = time.monotonic()

    def complete(self, result: str = "") -> None:
        self.status = "concluída"
        self.finished_at = time.monotonic()
        self.result = result

    def cancel(self) -> None:
        self.status = "cancelada"
        self.finished_at = time.monotonic()

    def fail(self, error: str) -> None:
        self.status = "falhou"
        self.finished_at = time.monotonic()
        self.error = error


@dataclass
class Task:
    id: str
    name: str
    state: TaskState = TaskState.PENDING
    steps: list[TaskStep] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created_at: float = field(default_factory=time.monotonic)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    outcome_detail: str = ""

    def start(self) -> None:
        if self.state == TaskState.CANCELLED:
            return
        self.state = TaskState.RUNNING
        self.started_at = time.monotonic()

    def add_step(self, step_name: str) -> TaskStep:
        step = TaskStep(name=step_name)
        self.steps.append(step)
        return step

    def cancel(self, reason: str = "Operação cancelada pelo usuário") -> None:
        self.cancel_event.set()
        self.state = TaskState.CANCELLED
        self.finished_at = time.monotonic()
        self.outcome_detail = reason
        for s in self.steps:
            if s.status in ("pendente", "executando"):
                s.cancel()
        try:
            from core.task_persistence import clear_persisted_task
            clear_persisted_task()
        except Exception:
            pass

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set() or self.state == TaskState.CANCELLED

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise TaskCancelledError(self.outcome_detail or "Tarefa cancelada.")

    def complete(self, outcome: str = "Concluída com sucesso") -> None:
        if self.is_cancelled():
            return
        self.state = TaskState.COMPLETED
        self.finished_at = time.monotonic()
        self.outcome_detail = outcome
        try:
            from core.task_persistence import clear_persisted_task
            clear_persisted_task()
        except Exception:
            pass

    def revert(self, outcome: str = "Revertida com sucesso") -> None:
        self.state = TaskState.REVERTED
        self.finished_at = time.monotonic()
        self.outcome_detail = outcome
        try:
            from core.task_persistence import clear_persisted_task
            clear_persisted_task()
        except Exception:
            pass

    def partial(self, outcome: str = "Concluída parcialmente") -> None:
        if self.is_cancelled():
            return
        self.state = TaskState.PARTIAL
        self.finished_at = time.monotonic()
        self.outcome_detail = outcome
        try:
            from core.task_persistence import save_persisted_task, make_idempotency_key
            save_persisted_task({
                "task_id": self.id,
                "user_request": self.name,
                "status": "PAUSED_OFFLINE",
                "completed_steps": [
                    {"step_id": s.name, "idempotency_key": make_idempotency_key(self.id, i, s.name), "result": "ok"}
                    for i, s in enumerate(self.steps) if s.status == "concluída"
                ],
                "pending_steps": [
                    {"step_id": s.name, "idempotency_key": make_idempotency_key(self.id, i, s.name), "action": s.name}
                    for i, s in enumerate(self.steps) if s.status != "concluída"
                ],
            })
        except Exception:
            pass

    def get_outcome(self) -> dict:
        """Returns structured outcome info with one of the 4 mandatory states:
        'concluída', 'cancelada', 'revertida', or 'parcial'."""
        st = self.state.value if isinstance(self.state, TaskState) else str(self.state)
        if st not in ("concluída", "cancelada", "revertida", "parcial"):
            st = "parcial"
        return {
            "task_id": self.id,
            "name": self.name,
            "desfecho": st,
            "detalhe": self.outcome_detail or "",
            "etapas_total": len(self.steps),
            "etapas_concluidas": sum(1 for s in self.steps if s.status == "concluída"),
        }

    def format_outcome(self) -> str:
        out = self.get_outcome()
        det = f" ({out['detalhe']})" if out['detalhe'] else ""
        return f"Tarefa '{self.name}': {out['desfecho']}{det}"


class TaskManager:
    def __init__(self):
        self._tasks: dict[str, Task] = {}
        self._active_task_id: Optional[str] = None
        self._lock = threading.RLock()
        self._global_cancel_event = threading.Event()
        self._cancel_callbacks: list[Callable[[], None]] = []

    def create_task(self, name: str, steps: list[str] | None = None) -> Task:
        with self._lock:
            # Each newly created task starts with a clean cancellation flag
            self._global_cancel_event.clear()
            task_id = f"task_{uuid.uuid4().hex[:8]}"
            task = Task(id=task_id, name=name)
            if steps:
                for s in steps:
                    task.add_step(s)
            self._tasks[task_id] = task
            self._active_task_id = task_id
            try:
                from core.task_persistence import save_persisted_task, make_idempotency_key
                task_dict = {
                    "task_id": task_id,
                    "user_request": name,
                    "status": "RUNNING",
                    "completed_steps": [],
                    "pending_steps": [
                        {
                            "step_id": f"step_{i}",
                            "idempotency_key": make_idempotency_key(task_id, i, s),
                            "action": s,
                            "params": {},
                        }
                        for i, s in enumerate(steps or [name])
                    ],
                }
                save_persisted_task(task_dict)
            except Exception:
                pass
            return task

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def get_active_task(self) -> Optional[Task]:
        with self._lock:
            if self._active_task_id:
                task = self._tasks.get(self._active_task_id)
                if task and task.state in (TaskState.PENDING, TaskState.RUNNING):
                    return task
            return None

    def clear_active_task(self, task_id: Optional[str] = None) -> None:
        """Clear the active task reference when a task completes or finishes aborting."""
        with self._lock:
            if task_id is None or self._active_task_id == task_id:
                self._active_task_id = None

    def set_active_task(self, task: Task) -> None:
        with self._lock:
            self._tasks[task.id] = task
            self._active_task_id = task.id

    def cancel_active_task(self, reason: str = "Cancelamento solicitado") -> bool:
        with self._lock:
            task = self.get_active_task()
            if task and not task.is_cancelled():
                task.cancel(reason)
                self._trigger_callbacks()
                return True
            return False

    def stop_all(self, reason: str = "Parada de emergência solicitada") -> int:
        """Central emergency stop point called by voice, UI button 🛑, or Ctrl+Shift+X.
        Cancels all active and pending tasks, sets global cancel event, and executes all callbacks.
        """
        with self._lock:
            self._global_cancel_event.set()
            count = 0
            for task in self._tasks.values():
                if task.state in (TaskState.PENDING, TaskState.RUNNING):
                    task.cancel(reason)
                    count += 1
            if self._active_task_id:
                active = self._tasks.get(self._active_task_id)
                if active and not active.is_cancelled():
                    active.cancel(reason)
            self._active_task_id = None

            try:
                from core.logger import get_logger
                get_logger("jarvis").info(f"TaskManager: stop_all triggered ({reason}) | {count} tasks cancelled")
            except Exception:
                pass

            self._trigger_callbacks()
            return count

    def cancel_all(self, reason: str = "Cancelamento geral ativado") -> int:
        return self.stop_all(reason)

    def reset_cancellation(self) -> None:
        with self._lock:
            self._global_cancel_event.clear()
            if self._active_task_id:
                task = self._tasks.get(self._active_task_id)
                if task and task.is_cancelled():
                    self._active_task_id = None

    def is_cancelled(self) -> bool:
        if self._global_cancel_event.is_set():
            return True
        with self._lock:
            if self._active_task_id:
                task = self._tasks.get(self._active_task_id)
                if task and task.is_cancelled():
                    return True
        return False

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise TaskCancelledError("Operação cancelada.")

    def register_cancel_callback(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb not in self._cancel_callbacks:
                self._cancel_callbacks.append(cb)

    def unregister_cancel_callback(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._cancel_callbacks:
                self._cancel_callbacks.remove(cb)

    def _trigger_callbacks(self) -> None:
        callbacks = list(self._cancel_callbacks)
        for cb in callbacks:
            try:
                cb()
            except Exception as e:
                print(f"[TaskManager] Callback error: {e}")

    def emergency_stop(self, reason: str = "Parada de emergência ativada") -> int:
        """Immediate stop invoked via voice, UI button, or global emergency hotkey."""
        return self.stop_all(reason)


# ── Global singleton and convenience module functions ─────────────────────────
_default_manager = TaskManager()


def create_task(name: str, steps: list[str] | None = None) -> Task:
    return _default_manager.create_task(name, steps)


def get_task(task_id: str) -> Optional[Task]:
    return _default_manager.get_task(task_id)


def get_active_task() -> Optional[Task]:
    return _default_manager.get_active_task()


def clear_active_task(task_id: Optional[str] = None) -> None:
    _default_manager.clear_active_task(task_id)


def new_user_order(name: str = "user_order", steps: list[str] | None = None) -> Task:
    _default_manager.reset_cancellation()
    return _default_manager.create_task(name, steps)


def set_active_task(task: Task) -> None:
    _default_manager.set_active_task(task)


def cancel_active_task(reason: str = "Cancelamento solicitado") -> bool:
    return _default_manager.cancel_active_task(reason)


def stop_all(reason: str = "Parada de emergência solicitada") -> int:
    return _default_manager.stop_all(reason)


def cancel_all(reason: str = "Cancelamento geral ativado") -> int:
    return _default_manager.stop_all(reason)


def reset_cancellation() -> None:
    _default_manager.reset_cancellation()


def is_cancelled() -> bool:
    return _default_manager.is_cancelled()


def check_cancelled() -> None:
    _default_manager.check_cancelled()


def emergency_stop(reason: str = "Parada de emergência ativada") -> int:
    return _default_manager.stop_all(reason)


def register_cancel_callback(cb: Callable[[], None]) -> None:
    _default_manager.register_cancel_callback(cb)


def unregister_cancel_callback(cb: Callable[[], None]) -> None:
    _default_manager.unregister_cancel_callback(cb)


def is_cancel_voice_command(text: str) -> bool:
    """Determine if user speech contains an imperative cancel/stop request.

    Uses centralized semantic intent classification from core.semantic_intent.
    Returns True ONLY for actionable cancellations (speech interrupt, task cancel, emergency stop),
    and False for negations, conversational phrases, inquiries, or prepositions.
    """
    from core.semantic_intent import classify_voice_intent
    return classify_voice_intent(text).is_cancellation
