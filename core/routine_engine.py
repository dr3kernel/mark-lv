"""
core/routine_engine.py — Motor de Rotinas Declarativas do JARVIS MARK LV (v1)

Módulo isolado de orquestração sequencial de ferramentas.
Toda dependência externa é fornecida exclusivamente via injeção de dependências:
- tool_dispatcher
- confirm_gate
- clock (função de data/hora para testes determinísticos)
- predicados de ocupação (speech_in_progress, tool_in_flight, is_connected)
- logger

Proibido:
- Não importa main, ui, PyQt6 nem executa código arbitrário (eval/exec/subprocess/shell).
- Não acessa microfone, rede direta ou credenciais.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import inspect
import json
import logging
import os
import re
from datetime import datetime, timedelta, time as dt_time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("jarvis.routines")

# ── Allowlist e Políticas Estritas (Decisão D7) ──────────────────────────────
ALLOWLIST_V1: Set[str] = {
    "get_current_time",
    "system_status",
    "recall_memory",
    "weather_report",
    "web_search",
    "flight_finder",
    "window_manager",
    "open_app",
    "video_player",
    "youtube_video",
    "reminder",
    "manage_monitor",
    "save_memory",
}

READ_ONLY_TOOLS: Set[str] = {
    "get_current_time",
    "system_status",
    "recall_memory",
    "weather_report",
    "web_search",
    "flight_finder",
    "screen_process",
}

# Teto estrito de somente leitura para admissão da política 'continue' (Regra 11)
PROMPT_READ_ONLY_CEILING: Set[str] = {
    "get_current_time",
    "system_status",
    "recall_memory",
    "weather_report",
    "web_search",
    "flight_finder",
}

# Ferramentas presentes em ambas as definições (interseção estrita para continue)
SAFE_CONTINUE_TOOLS: Set[str] = READ_ONLY_TOOLS & PROMPT_READ_ONLY_CEILING

SENSITIVE_TOOLS: Set[str] = {
    "screen_process",
    "close_camera",
}

AUTOMATIC_TRIGGERS: Set[str] = {"boot", "schedule", "interval"}

# Padrões para mascaramento estrito de segurança no log de auditoria
SENSITIVE_PATTERNS = [
    (re.compile(r"(AIza[0-9A-Za-z-_]+)", re.IGNORECASE), "AIza[REDACTED]"),
    (re.compile(r"(ghp_[0-9A-Za-z]+)", re.IGNORECASE), "ghp_[REDACTED]"),
    (re.compile(r"(Bearer\s+[a-zA-Z0-9_\-\.]+)", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)", re.IGNORECASE), "[EMAIL_REDACTED]"),
    (re.compile(r"([A-Za-z]:\\Users\\[^\s\"']+)", re.IGNORECASE), "[USER_PATH_REDACTED]"),
]


def mask_sensitive_data(value: Any) -> Any:
    """Mascara recursivamente strings, dicionários e listas contendo dados sensíveis."""
    if isinstance(value, str):
        masked = value
        for pattern, replacement in SENSITIVE_PATTERNS:
            masked = pattern.sub(replacement, masked)
        return masked
    elif isinstance(value, dict):
        return {k: mask_sensitive_data(v) for k, v in value.items()}
    elif isinstance(value, list):
        return [mask_sensitive_data(v) for v in value]
    return value


class RoutineValidationError(ValueError):
    """Exceção levantada quando uma rotina falha na validação de esquema ou permissão."""
    pass


class RoutineSecurityError(PermissionError):
    """Exceção levantada em violação estrita de segurança ou integridade."""
    pass


class RoutineQuarantineError(RuntimeError):
    """Exceção levantada quando as rotinas foram postas em quarentena por violação de integridade."""
    pass


@dataclasses.dataclass
class RoutineStep:
    step_id: str
    tool: str
    parameters: Dict[str, Any]
    timeout_s: float = 15.0
    speak_output: bool = False
    on_error: Optional[str] = None
    voice_notification: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> RoutineStep:
        if not isinstance(data, dict):
            raise RoutineValidationError("Passo da rotina deve ser um objeto JSON.")
        step_id = str(data.get("step_id", "")).strip()
        if not step_id:
            raise RoutineValidationError("Passo sem 'step_id' válido.")
        tool = str(data.get("tool", "")).strip()
        if not tool:
            raise RoutineValidationError(f"Passo '{step_id}' sem 'tool' especificada.")
        params = data.get("parameters", {})
        if not isinstance(params, dict):
            raise RoutineValidationError(f"Passo '{step_id}' com 'parameters' inválido (deve ser dicionário).")
        timeout_s = float(data.get("timeout_s", 15.0))
        if timeout_s <= 0 or timeout_s > 300.0:
            raise RoutineValidationError(f"Passo '{step_id}' com timeout_s inválido ({timeout_s}).")
        speak_output = bool(data.get("speak_output", False))
        voice_notification = bool(data.get("voice_notification", False))

        raw_on_error = data.get("on_error")
        on_error: Optional[str] = None
        if raw_on_error is not None:
            on_error = str(raw_on_error).lower().strip()
            if on_error not in ("abort", "continue"):
                raise RoutineValidationError(
                    f"Passo '{step_id}' com política 'on_error' inválida: '{on_error}'. Use 'abort' ou 'continue'."
                )

        return cls(
            step_id=step_id,
            tool=tool,
            parameters=copy.deepcopy(params),
            timeout_s=timeout_s,
            speak_output=speak_output,
            on_error=on_error,
            voice_notification=voice_notification,
        )

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "step_id": self.step_id,
            "tool": self.tool,
            "parameters": copy.deepcopy(self.parameters),
            "timeout_s": self.timeout_s,
            "speak_output": self.speak_output,
            "voice_notification": self.voice_notification,
        }
        if self.on_error is not None:
            d["on_error"] = self.on_error
        return d


@dataclasses.dataclass
class RoutineDefinition:
    id: str
    name: str
    description: str
    enabled: bool
    trigger: Dict[str, Any]
    steps: List[RoutineStep]
    on_error: str = "abort"
    allow_sensitive: bool = False
    cooldown_seconds: int = 60
    conditions: Dict[str, Any] = dataclasses.field(default_factory=dict)
    voice_notification: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any], created_via_voice: bool = False) -> RoutineDefinition:
        if not isinstance(data, dict):
            raise RoutineValidationError("Definição de rotina deve ser um dicionário.")
        r_id = str(data.get("id", "")).strip()
        if not r_id or not re.match(r"^[a-zA-Z0-9_-]+$", r_id):
            raise RoutineValidationError(f"ID de rotina inválido: '{r_id}'. Use letras, números, '-' ou '_'.")
        name = str(data.get("name", "")).strip()
        if not name:
            raise RoutineValidationError(f"Rotina '{r_id}' requer um 'name' não vazio.")
        description = str(data.get("description", "")).strip()

        # Decisão D6: Criada/editada por voz nasce obrigatoriamente desabilitada
        enabled = False if created_via_voice else bool(data.get("enabled", False))
        allow_sensitive = bool(data.get("allow_sensitive", False))
        voice_notification = bool(data.get("voice_notification", False))

        on_error = str(data.get("on_error", "abort")).lower().strip()
        if on_error not in ("abort", "continue"):
            raise RoutineValidationError(f"Política 'on_error' inválida: '{on_error}'. Use 'abort' ou 'continue'.")

        cooldown_s = int(data.get("cooldown_seconds", 60))
        if cooldown_s < 0:
            raise RoutineValidationError(f"cooldown_seconds não pode ser negativo ({cooldown_s}).")

        trigger = data.get("trigger", {})
        if not isinstance(trigger, dict) or "type" not in trigger:
            raise RoutineValidationError(f"Rotina '{r_id}' requer 'trigger' com campo 'type'.")
        t_type = str(trigger.get("type", "")).lower().strip()
        if t_type not in ("boot", "schedule", "interval", "voice_intent", "system_event", "manual"):
            raise RoutineValidationError(f"Tipo de gatilho desconhecido: '{t_type}'.")

        raw_steps = data.get("steps", [])
        if not isinstance(raw_steps, list) or len(raw_steps) == 0:
            raise RoutineValidationError(f"Rotina '{r_id}' deve conter pelo menos um passo em 'steps'.")

        steps: List[RoutineStep] = []
        for s in raw_steps:
            step = RoutineStep.from_dict(s)
            tool = step.tool

            # Decisão D7: Verificação da allowlist e ferramentas sensíveis
            if tool in SENSITIVE_TOOLS:
                if not allow_sensitive:
                    raise RoutineValidationError(
                        f"Ferramenta sensível '{tool}' requer 'allow_sensitive=true' na rotina '{r_id}'."
                    )
                if t_type in AUTOMATIC_TRIGGERS:
                    raise RoutineValidationError(
                        f"Ferramenta sensível '{tool}' é terminantemente proibida em gatilhos automáticos ('{t_type}')."
                    )
            elif tool not in ALLOWLIST_V1:
                raise RoutineValidationError(
                    f"Ferramenta '{tool}' recusada pela allowlist estrita da v1 (rotina '{r_id}')."
                )

            # Decisão D3: 'continue' por passo ou herdado só é admitido se a ferramenta for de leitura estrita (Safe Continue)
            effective_step_on_error = step.on_error if step.on_error is not None else on_error
            if effective_step_on_error == "continue" and tool not in SAFE_CONTINUE_TOOLS:
                raise RoutineValidationError(
                    f"Passo '{step.step_id}' da rotina '{r_id}' possui on_error='continue', mas ferramenta '{tool}' não é Somente Leitura. "
                    "Passos com efeitos colaterais ou reversíveis exigem on_error='abort'."
                )

            steps.append(step)

        conditions = data.get("conditions", {})
        if not isinstance(conditions, dict):
            conditions = {}

        return cls(
            id=r_id,
            name=name,
            description=description,
            enabled=enabled,
            trigger=copy.deepcopy(trigger),
            steps=steps,
            on_error=on_error,
            allow_sensitive=allow_sensitive,
            cooldown_seconds=cooldown_s,
            conditions=copy.deepcopy(conditions),
            voice_notification=voice_notification,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "enabled": self.enabled,
            "allow_sensitive": self.allow_sensitive,
            "trigger": copy.deepcopy(self.trigger),
            "conditions": copy.deepcopy(self.conditions),
            "cooldown_seconds": self.cooldown_seconds,
            "on_error": self.on_error,
            "voice_notification": self.voice_notification,
            "steps": [s.to_dict() for s in self.steps],
        }


class RoutineEngine:
    """Motor de execução e orquestração de rotinas declarativas."""

    def __init__(
        self,
        config_path: Path | str,
        ledger_path: Path | str,
        tool_dispatcher: Callable[[str, Dict[str, Any]], Awaitable[Any] | Any],
        confirm_gate: Optional[Callable[[str, str, str, Callable[[], Any]], Any]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        is_speech_in_progress: Optional[Callable[[], bool]] = None,
        is_tool_in_flight: Optional[Callable[[], bool]] = None,
        is_session_connected: Optional[Callable[[], bool]] = None,
        audit_logger: Optional[Callable[[str], None]] = None,
        boot_delay_seconds: float = 15.0,
    ):
        self.config_path = Path(config_path)
        self.hash_path = Path(str(config_path) + ".hash")
        self.ledger_path = Path(ledger_path)
        self.tool_dispatcher = tool_dispatcher
        self.confirm_gate = confirm_gate
        self.clock = clock or datetime.now
        self.is_speech_in_progress = is_speech_in_progress or (lambda: False)
        self.is_tool_in_flight = is_tool_in_flight or (lambda: False)
        self.is_session_connected = is_session_connected or (lambda: True)
        self.audit_logger = audit_logger or (lambda msg: logger.info(msg))
        self.boot_delay_seconds = boot_delay_seconds

        self._routines: Dict[str, RoutineDefinition] = {}
        self._quarantine: bool = False
        self._quarantine_reason: str = ""
        self._kill_switch_active: bool = False
        self._active_routine_id: Optional[str] = None
        self._current_cancel_event: Optional[asyncio.Event] = None
        self._boot_time: Optional[datetime] = None
        self._ledger: Dict[str, Any] = {}
        self._lock = asyncio.Lock()

    # ── Auditoria Segura ─────────────────────────────────────────────────────

    def log_audit(self, event_type: str, details: Dict[str, Any]) -> None:
        """Registra evento auditável com mascaramento de parâmetros sensíveis."""
        safe_details = mask_sensitive_data(details)
        msg = f"[ROUTINE_AUDIT] event={event_type} | {json.dumps(safe_details, ensure_ascii=False)}"
        self.audit_logger(msg)

    # ── Integridade e Quarentena (Decisão D4) ─────────────────────────────────

    @staticmethod
    def compute_sha256(data_bytes: bytes) -> str:
        return hashlib.sha256(data_bytes).hexdigest()

    def _verify_integrity(self, content_bytes: bytes) -> bool:
        if not self.hash_path.exists():
            # Se não há hash gravado, gera no primeiro save legítimo
            return True
        try:
            expected = self.hash_path.read_text(encoding="utf-8").strip()
            actual = self.compute_sha256(content_bytes)
            return actual == expected
        except Exception as e:
            self.log_audit("INTEGRITY_READ_ERROR", {"error": str(e)})
            return False

    @property
    def is_killed(self) -> bool:
        """Indica se o kill switch de emergência está ativado (somente leitura, H1)."""
        return self._kill_switch_active

    @property
    def is_quarantined(self) -> bool:
        """Indica se o motor de rotinas está em quarentena (somente leitura, H1)."""
        return self._quarantine

    def _apply_quarantine(self, reason: str) -> None:
        self._quarantine = True
        self._quarantine_reason = reason
        for r in self._routines.values():
            r.enabled = False
        self.log_audit("QUARANTINE_ENGAGED", {"reason": reason})

    def clear_quarantine(
        self,
        user_approval: bool | Callable[[], bool] | None = None,
        *,
        allow_bool_for_testing: bool = False,
    ) -> bool:
        """Desativa a quarentena mediante aprovação explícita do usuário (Decisão D4 e H2)."""
        if isinstance(user_approval, bool):
            if not allow_bool_for_testing:
                self.log_audit("QUARANTINE_LIFT_DENIED", {"reason": "Booleanos literais não são permitidos em produção."})
                raise RoutineSecurityError(
                    "Desativação de quarentena exige aprovação explícita via callable no momento da chamada; "
                    "booleanos literais só são aceitos em testes com allow_bool_for_testing=True."
                )
            approved = user_approval
        elif callable(user_approval):
            try:
                approved = bool(user_approval())
            except Exception as e:
                self.log_audit("QUARANTINE_LIFT_CALLBACK_ERROR", {"error": str(e)})
                approved = False
        else:
            approved = False

        if not approved:
            self.log_audit("QUARANTINE_LIFT_DENIED", {"reason": "Aprovação explícita do usuário não fornecida."})
            raise RoutineSecurityError("Desativação de quarentena exige aprovação explícita do usuário.")

        self._quarantine = False
        self._quarantine_reason = ""
        self.log_audit("QUARANTINE_LIFTED_BY_USER", {})
        return True

    def lift_quarantine_with_approval(
        self,
        user_approval: bool | Callable[[], bool] = False,
        *,
        allow_bool_for_testing: bool = False,
    ) -> None:
        """Exige reaprovação explícita do usuário para desativar a quarentena."""
        self.clear_quarantine(user_approval=user_approval, allow_bool_for_testing=allow_bool_for_testing)

    async def aclear_quarantine(
        self,
        user_approval: bool | Callable[[], Any] | None = None,
        *,
        allow_bool_for_testing: bool = False,
        timeout_s: float = 60.0,
    ) -> bool:
        """Versão assíncrona para desativação de quarentena com suporte a confirm_gate assíncrono (H2)."""
        if isinstance(user_approval, bool):
            if not allow_bool_for_testing:
                self.log_audit("QUARANTINE_LIFT_DENIED", {"reason": "Booleanos literais não são permitidos em produção."})
                raise RoutineSecurityError(
                    "Desativação de quarentena exige aprovação explícita via callable/gate; "
                    "booleanos literais só são aceitos em testes com allow_bool_for_testing=True."
                )
            approved = user_approval
        elif callable(user_approval):
            try:
                res = user_approval()
                if asyncio.iscoroutine(res) or inspect.isawaitable(res):
                    res = await res
                approved = bool(res)
            except Exception as e:
                self.log_audit("QUARANTINE_LIFT_CALLBACK_ERROR", {"error": str(e)})
                approved = False
        elif user_approval is None and self.confirm_gate is not None:
            approved = await self._request_gate_approval("clear_quarantine", "Desativar quarentena de rotinas", timeout_s=timeout_s)
        else:
            approved = False

        if not approved:
            self.log_audit("QUARANTINE_LIFT_DENIED", {"reason": "Aprovação explícita do usuário não fornecida."})
            raise RoutineSecurityError("Desativação de quarentena exige aprovação explícita do usuário.")

        self._quarantine = False
        self._quarantine_reason = ""
        self.log_audit("QUARANTINE_LIFTED_BY_USER", {})
        return True

    # ── Persistência Atômica e Armazenamento ─────────────────────────────────

    def load_routines(self) -> None:
        """Carrega rotinas do disco com verificação de integridade e quarentena."""
        self.load_ledger()
        if not self.config_path.exists():
            self._routines = {}
            return

        try:
            raw_bytes = self.config_path.read_bytes()
            if not self._verify_integrity(raw_bytes):
                # Tenta carregar as rotinas para inspeção, mas forçando enabled=False
                try:
                    data = json.loads(raw_bytes.decode("utf-8"))
                    for r_data in data.get("routines", []):
                        r = RoutineDefinition.from_dict(r_data, created_via_voice=False)
                        r.enabled = False
                        self._routines[r.id] = r
                except Exception:
                    self._routines = {}
                self._apply_quarantine("Falha de integridade: hash de config/routines.json divergente.")
                return

            data = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(data, dict) or "routines" not in data:
                raise RoutineValidationError("Formato raiz inválido: esperado objeto com chave 'routines'.")

            loaded: Dict[str, RoutineDefinition] = {}
            for r_data in data.get("routines", []):
                routine = RoutineDefinition.from_dict(r_data, created_via_voice=False)
                loaded[routine.id] = routine

            self._routines = loaded
            self.log_audit("ROUTINES_LOADED", {"count": len(loaded)})
        except Exception as e:
            self._apply_quarantine(f"Falha na carga/validação do JSON: {e}")

    def save_routines(self) -> None:
        """Salva rotinas e hash de integridade de forma atômica."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = self.config_path.with_suffix(".tmp")
        tmp_hash = self.hash_path.with_suffix(".tmp")

        payload = {
            "version": "1.0",
            "routines": [r.to_dict() for r in self._routines.values()],
        }
        encoded = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        hash_val = self.compute_sha256(encoded)

        # 1. Escreve arquivo temporário com flush
        with open(tmp_file, "wb") as f:
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())

        # 2. Escreve arquivo temporário de hash com flush
        with open(tmp_hash, "w", encoding="utf-8") as f:
            f.write(hash_val)
            f.flush()
            os.fsync(f.fileno())

        # 3. Substituições atômicas (replace)
        os.replace(tmp_file, self.config_path)
        os.replace(tmp_hash, self.hash_path)

        self.log_audit("ROUTINES_SAVED_ATOMIC", {"count": len(self._routines), "hash": hash_val})

    # ── Ledger Idempotente (Prevenção de Duplicações) ────────────────────────

    def load_ledger(self) -> None:
        if not self.ledger_path.exists():
            self._ledger = {}
            return
        try:
            self._ledger = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except Exception:
            self._ledger = {}

    def save_ledger(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = self.ledger_path.with_suffix(".tmp")
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(self._ledger, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, self.ledger_path)

    def _make_dispatch_key(self, routine_id: str, trigger_type: str, timestamp_str: str) -> str:
        return f"{routine_id}:{trigger_type}:{timestamp_str}"

    def has_dispatched(self, routine_id: str, trigger_type: str, timestamp_str: str) -> bool:
        key = self._make_dispatch_key(routine_id, trigger_type, timestamp_str)
        entry = self._ledger.get(key)
        if not entry:
            return False
        # Se foi concluída ou iniciada recentemente, não repete
        return entry.get("status") in ("completed", "started", "uncertain")

    def record_dispatch(self, routine_id: str, trigger_type: str, timestamp_str: str, status: str) -> None:
        key = self._make_dispatch_key(routine_id, trigger_type, timestamp_str)
        self._ledger[key] = {
            "routine_id": routine_id,
            "trigger": trigger_type,
            "slot": timestamp_str,
            "status": status,
            "recorded_at": self.clock().isoformat(),
        }
        self.save_ledger()

    # ── API Pública do Motor ─────────────────────────────────────────────────

    def list_routines(self) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self._routines.values()]

    def get_routine(self, routine_id: str) -> Optional[RoutineDefinition]:
        return self._routines.get(routine_id)

    def register_routine(self, routine_dict: Dict[str, Any], created_via_voice: bool = False) -> RoutineDefinition:
        """Registra ou atualiza uma rotina. Se criada por voz, nasce desabilitada (D6)."""
        routine = RoutineDefinition.from_dict(routine_dict, created_via_voice=created_via_voice)
        self._routines[routine.id] = routine
        self.save_routines()
        self.log_audit("ROUTINE_REGISTERED", {"id": routine.id, "enabled": routine.enabled, "via_voice": created_via_voice})
        return routine

    def enable_routine(
        self,
        routine_id: str,
        user_approval: bool | Callable[[], bool] | None = None,
        *,
        allow_bool_for_testing: bool = False,
    ) -> bool:
        """Habilita uma rotina mediante aprovação explícita do usuário (Decisões D4, D6 e H2)."""
        if self._quarantine:
            raise RoutineQuarantineError(f"Sistema em quarentena: {self._quarantine_reason}")
        if routine_id not in self._routines:
            return False

        if isinstance(user_approval, bool):
            if not allow_bool_for_testing:
                self.log_audit("ENABLE_ROUTINE_DENIED", {"id": routine_id, "reason": "Booleanos literais não são permitidos em produção."})
                raise RoutineSecurityError(
                    f"Ativação da rotina '{routine_id}' requer aprovação explícita via callable; "
                    "booleanos literais só são aceitos em testes com allow_bool_for_testing=True."
                )
            approved = user_approval
        elif callable(user_approval):
            try:
                approved = bool(user_approval())
            except Exception as e:
                self.log_audit("ENABLE_ROUTINE_APPROVAL_ERROR", {"id": routine_id, "error": str(e)})
                approved = False
        else:
            approved = False

        if not approved:
            self.log_audit("ENABLE_ROUTINE_DENIED", {"id": routine_id, "reason": "Aprovação explícita do usuário não fornecida."})
            raise RoutineSecurityError(f"Ativação da rotina '{routine_id}' requer aprovação explícita do usuário.")

        self._routines[routine_id].enabled = True
        self.save_routines()
        self.log_audit("ROUTINE_ENABLED", {"id": routine_id})
        return True

    async def aenable_routine(
        self,
        routine_id: str,
        user_approval: bool | Callable[[], Any] | None = None,
        *,
        allow_bool_for_testing: bool = False,
        timeout_s: float = 60.0,
    ) -> bool:
        """Versão assíncrona para habilitação de rotina com suporte a confirm_gate assíncrono (H2)."""
        if self._quarantine:
            raise RoutineQuarantineError(f"Sistema em quarentena: {self._quarantine_reason}")
        if routine_id not in self._routines:
            return False

        if isinstance(user_approval, bool):
            if not allow_bool_for_testing:
                self.log_audit("ENABLE_ROUTINE_DENIED", {"id": routine_id, "reason": "Booleanos literais não são permitidos em produção."})
                raise RoutineSecurityError(
                    f"Ativação da rotina '{routine_id}' requer aprovação explícita via callable/gate; "
                    "booleanos literais só são aceitos em testes com allow_bool_for_testing=True."
                )
            approved = user_approval
        elif callable(user_approval):
            try:
                res = user_approval()
                if asyncio.iscoroutine(res) or inspect.isawaitable(res):
                    res = await res
                approved = bool(res)
            except Exception as e:
                self.log_audit("ENABLE_ROUTINE_APPROVAL_ERROR", {"id": routine_id, "error": str(e)})
                approved = False
        elif user_approval is None and self.confirm_gate is not None:
            approved = await self._request_gate_approval(
                f"enable_routine_{routine_id}",
                f"Ativar rotina '{routine_id}'",
                timeout_s=timeout_s,
            )
        else:
            approved = False

        if not approved:
            self.log_audit("ENABLE_ROUTINE_DENIED", {"id": routine_id, "reason": "Aprovação explícita do usuário não fornecida."})
            raise RoutineSecurityError(f"Ativação da rotina '{routine_id}' requer aprovação explícita do usuário.")

        self._routines[routine_id].enabled = True
        self.save_routines()
        self.log_audit("ROUTINE_ENABLED", {"id": routine_id})
        return True

    def disable_routine(self, routine_id: str) -> bool:
        if routine_id not in self._routines:
            return False
        self._routines[routine_id].enabled = False
        self.save_routines()
        self.log_audit("ROUTINE_DISABLED", {"id": routine_id})
        return True

    def notify_boot(self) -> None:
        """Registra o horário do boot para cálculo do atraso de disparo (D5)."""
        self._boot_time = self.clock()
        self.log_audit("BOOT_NOTIFIED", {"boot_time": self._boot_time.isoformat()})

    def stop_all(self, reason: str = "kill_switch") -> None:
        """Kill switch global: cancela a rotina em andamento e impede novos disparos."""
        self._kill_switch_active = True
        if self._current_cancel_event:
            self._current_cancel_event.set()
        self.log_audit("KILL_SWITCH_ENGAGED", {"active_routine": self._active_routine_id, "reason": reason})

    def resume_from_kill_switch(self) -> None:
        """Reativa o motor após acionamento do kill switch."""
        self._kill_switch_active = False
        self._current_cancel_event = None
        self.log_audit("KILL_SWITCH_RELEASED", {})

    # ── Execução Sequencial e Portão de Confirmação ──────────────────────────

    async def execute_routine(self, routine_id: str, dry_run: bool = False) -> Dict[str, Any]:
        """Executa sequencialmente os passos de uma rotina."""
        if self._quarantine:
            raise RoutineQuarantineError(f"Execução bloqueada por quarentena: {self._quarantine_reason}")

        if self._kill_switch_active:
            self.log_audit("EXECUTION_BLOCKED_KILL_SWITCH", {"id": routine_id})
            return {"status": "blocked", "reason": "kill_switch_active"}

        routine = self.get_routine(routine_id)
        if not routine:
            return {"status": "not_found", "id": routine_id}

        async with self._lock:
            local_cancel_event = asyncio.Event()
            self._active_routine_id = routine_id
            self._current_cancel_event = local_cancel_event
            self.log_audit("ROUTINE_START", {"id": routine_id, "dry_run": dry_run})

            try:
                step_results = []
                overall_status = "completed"

                for step in routine.steps:
                    if self._kill_switch_active or self._current_cancel_event.is_set():
                        overall_status = "cancelled"
                        self.log_audit("STEP_CANCELLED_KILL_SWITCH", {"step_id": step.step_id})
                        break

                    step_res = await self._execute_step(routine, step, dry_run=dry_run)
                    step_results.append(step_res)

                    if step_res["status"] == "failed":
                        effective_step_on_error = step.on_error if step.on_error is not None else routine.on_error
                        if effective_step_on_error == "abort":
                            overall_status = "failed"
                            self.log_audit("ROUTINE_ABORTED", {"failed_step": step.step_id})
                            break
                        else:
                            self.log_audit("ROUTINE_CONTINUED_ON_ERROR", {"failed_step": step.step_id})

                    elif step_res["status"] == "cancelled":
                        overall_status = "cancelled"
                        break

                report = {
                    "id": routine_id,
                    "status": overall_status,
                    "dry_run": dry_run,
                    "steps": step_results,
                    "timestamp": self.clock().isoformat(),
                }
                self.log_audit("ROUTINE_END", report)
                return report
            finally:
                if (
                    self._active_routine_id == routine_id
                    and (self._current_cancel_event is local_cancel_event or self._current_cancel_event is None)
                ):
                    self._active_routine_id = None
                    self._current_cancel_event = None

    async def _execute_step(self, routine: RoutineDefinition, step: RoutineStep, dry_run: bool) -> Dict[str, Any]:
        """Executa um passo individual com timeout, confirmação e dry-run."""
        t_start = self.clock()

        if dry_run:
            self.log_audit("DRY_RUN_STEP", {"step_id": step.step_id, "tool": step.tool, "params": step.parameters})
            return {
                "step_id": step.step_id,
                "tool": step.tool,
                "status": "dry_run_success",
                "output": "[DRY_RUN] Validação bem-sucedida, despacho real omitido.",
            }

        # Decisão D1: Confirmação humana com timeout estrito de 60 s
        # A confirmação é acionada se confirm_gate foi fornecido e a ferramenta ou ação solicitar
        if self.confirm_gate is not None:
            # Avalia se a ferramenta é sensível ou externa
            needs_confirm = step.tool in SENSITIVE_TOOLS or step.parameters.get("requires_confirmation", False)
            if needs_confirm:
                confirm_ok = await self._request_confirmation_with_timeout(step)
                if not confirm_ok:
                    self.log_audit("CONFIRMATION_TIMEOUT_OR_DENIED", {"step_id": step.step_id})
                    return {
                        "step_id": step.step_id,
                        "tool": step.tool,
                        "status": "cancelled",
                        "output": "Ação cancelada: confirmação não concedida ou expirada em 60s (Decisão D1).",
                        "silent_warning": True,
                    }

        try:
            # Despacho real assíncrono com timeout determinístico
            dispatch_coro = self._invoke_dispatcher(step.tool, step.parameters)
            output = await asyncio.wait_for(dispatch_coro, timeout=step.timeout_s)

            # ACH-04: Reconhecimento explícito de falha operacional retornada pelo dispatcher
            if isinstance(output, dict) and output.get("status") == "failed":
                err_msg = output.get("error", "Falha operacional reportada pelo despachante de ferramentas.")
                self.log_audit("STEP_ERROR", {"step_id": step.step_id, "error": str(err_msg)})
                return {
                    "step_id": step.step_id,
                    "tool": step.tool,
                    "status": "failed",
                    "error": str(err_msg),
                }

            return {
                "step_id": step.step_id,
                "tool": step.tool,
                "status": "success",
                "output": str(output),
            }
        except asyncio.TimeoutError:
            self.log_audit("STEP_TIMEOUT", {"step_id": step.step_id, "timeout_s": step.timeout_s})
            return {
                "step_id": step.step_id,
                "tool": step.tool,
                "status": "failed",
                "error": f"Timeout após {step.timeout_s}s de execução.",
            }
        except Exception as e:
            self.log_audit("STEP_ERROR", {"step_id": step.step_id, "error": str(e)})
            return {
                "step_id": step.step_id,
                "tool": step.tool,
                "status": "failed",
                "error": str(e),
            }

    async def _invoke_dispatcher(self, tool: str, parameters: Dict[str, Any]) -> Any:
        res = self.tool_dispatcher(tool, parameters)
        if asyncio.iscoroutine(res):
            return await res
        return res

    async def _request_gate_approval(
        self,
        action_name: str,
        description: str,
        details: str = "",
        timeout_s: float = 60.0,
    ) -> bool:
        """Aguarda confirmação no máximo por timeout_s via confirm_gate. Se expirar ou falhar, retorna False."""
        if self.confirm_gate is None:
            return False

        loop = asyncio.get_running_loop()
        done_event = asyncio.Event()
        approval_result = {"approved": False}

        def on_resolve(approved: bool = True):
            approval_result["approved"] = bool(approved)
            loop.call_soon_threadsafe(done_event.set)

        try:
            self.confirm_gate(
                action_name,
                description,
                details,
                lambda: on_resolve(True),
            )
        except Exception as e:
            self.log_audit("CONFIRM_GATE_INVOKE_ERROR", {"error": str(e)})
            return False

        try:
            await asyncio.wait_for(done_event.wait(), timeout=timeout_s)
            return approval_result["approved"]
        except asyncio.TimeoutError:
            return False

    async def _request_confirmation_with_timeout(self, step: RoutineStep, timeout_s: float = 60.0) -> bool:
        """D1: Aguarda confirmação no máximo por timeout_s (60s). Se expirar, retorna False."""
        return await self._request_gate_approval(
            f"routine_{step.step_id}",
            f"Rotina: {step.tool}",
            f"Parâmetros: {step.parameters}",
            timeout_s=timeout_s,
        )

    # ── Agendador Determinístico e Tick (Decisões D5 e Horários) ──────────────

    def tick(self, now: Optional[datetime] = None) -> List[str]:
        """Avalia se há rotinas elegíveis para disparo no momento `now`."""
        if self._quarantine or self._kill_switch_active:
            return []

        cur_time = now or self.clock()
        dispatched_ids: List[str] = []

        # Decisão D5: Não dispara se houver fala do assistente ou ferramenta em voo
        if self.is_speech_in_progress() or self.is_tool_in_flight():
            self.log_audit("TICK_DEFERRED_OCCUPIED", {
                "speech_in_progress": self.is_speech_in_progress(),
                "tool_in_flight": self.is_tool_in_flight(),
            })
            return []

        # Decisão D5: Gatilho de boot requer atraso mínimo (padrão 15s) e sessão conectada
        can_run_boot = False
        if self._boot_time is not None:
            elapsed = (cur_time - self._boot_time).total_seconds()
            can_run_boot = elapsed >= self.boot_delay_seconds and self.is_session_connected()

        for routine in self._routines.values():
            if not routine.enabled:
                continue

            t_type = routine.trigger.get("type", "")

            # 1. Gatilho de Boot
            if t_type == "boot":
                slot = "boot_slot"
                if can_run_boot and not self.has_dispatched(routine.id, "boot", slot):
                    self.record_dispatch(routine.id, "boot", slot, "started")
                    dispatched_ids.append(routine.id)

            # 2. Gatilho de Schedule (HH:MM diário / dias da semana)
            elif t_type == "schedule":
                sched_time_str = routine.trigger.get("time", "")
                days_filter = routine.trigger.get("days", [])  # ex: ["mon", "tue", ...]

                if sched_time_str:
                    try:
                        target_h, target_m = map(int, sched_time_str.split(":"))
                        if cur_time.hour == target_h and cur_time.minute == target_m:
                            # Filtro de dias da semana
                            cur_day_short = cur_time.strftime("%a").lower()
                            if not days_filter or cur_day_short in [d.lower() for d in days_filter]:
                                slot = cur_time.strftime("%Y-%m-%d_%H:%M")
                                if not self.has_dispatched(routine.id, "schedule", slot):
                                    self.record_dispatch(routine.id, "schedule", slot, "started")
                                    dispatched_ids.append(routine.id)
                    except Exception as e:
                        self.log_audit("SCHEDULE_PARSE_ERROR", {"id": routine.id, "error": str(e)})

        return dispatched_ids
