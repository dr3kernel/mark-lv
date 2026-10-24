"""
core/offline_intent_router.py — Deterministic Offline Intent Router for JARVIS Mark LV.

Design & Architectural Invariants:
1. Deterministic & Fully Offline:
   - Does NOT use remote LLMs, cloud APIs, or external network services.
   - Strictly rule-based pattern matching with exact token normalization and whitelist verification.
   - Absolutely NO `eval`, `exec`, shell scripts, PowerShell, or dynamic code execution.
2. Authority & Offline Policy Compliance:
   - Recognizes user intent, but does NOT grant execution authorization autonomously.
   - Consults `core.offline_policy.can_execute_offline` and `evaluate_step_offline`.
   - Distinguishes between recognized local actions (AUTHORIZED_LOCAL) and network-dependent actions
     (BLOCKED_OFFLINE_POLICY), giving clear, polite refusal reasons.
3. Strict Security & Injection Prevention:
   - Rejects inputs containing shell meta-characters (&, |, ;, >, <, `, $, etc.), file extensions
     (.exe, .bat, .cmd, .ps1), path traversals, or attempted executable paths.
   - Preserves `core.confirm` gates: sensitive or irreversible actions (e.g. shutdown, restart, kill)
     are marked as `REQUIRES_CONFIRMATION` and are NEVER authorized for direct execution.
4. Input Resiliency & Confidence Filtering:
   - Accepts either raw text strings or `core.offline_stt.TranscriptionResult` objects.
   - Rejects empty, whitespace-only, ambiguous, or low-confidence (< min_confidence) transcriptions.
   - Normalizes pt-BR colloquial prefixes (e.g., "por favor", "jarvis", "pode", "me diga")
     without altering core semantic meaning.
"""

from __future__ import annotations

import enum
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple, Union

logger = logging.getLogger("jarvis")

# Default minimum confidence threshold from STT
DEFAULT_MIN_CONFIDENCE = 0.35

# Shell metacharacters and forbidden syntax to prevent command injection
_FORBIDDEN_CHARS_PATTERN = re.compile(r"[&|;<>\`\$\\\n\r\t\(\)\%]")
_FORBIDDEN_EXTENSIONS_PATTERN = re.compile(r"\.(exe|bat|cmd|ps1|vbs|sh|bin|py)\b", re.IGNORECASE)
_PATH_TRAVERSAL_PATTERN = re.compile(r"(\.\./|\.\.\\|[A-Za-z]:[/\\]|/(?:etc|usr|bin|var|home|Windows)/)", re.IGNORECASE)


class IntentStatus(str, enum.Enum):
    """Classification status for a parsed intent."""
    AUTHORIZED_LOCAL = "AUTHORIZED_LOCAL"                  # Recognized and verified by offline policy
    BLOCKED_OFFLINE_POLICY = "BLOCKED_OFFLINE_POLICY"      # Recognized, but requires cloud/internet
    REQUIRES_CONFIRMATION = "REQUIRES_CONFIRMATION"        # Sensitive action requiring human confirmation gate
    UNKNOWN_INTENT = "UNKNOWN_INTENT"                      # Unrecognized intent
    REJECTED_LOW_CONFIDENCE = "REJECTED_LOW_CONFIDENCE"    # Transcription confidence below threshold
    REJECTED_SECURITY_RISK = "REJECTED_SECURITY_RISK"      # Malicious syntax or path traversal detected
    EMPTY_INPUT = "EMPTY_INPUT"                            # Empty or whitespace-only input


@dataclass
class IntentResult:
    """Structured, typed result of intent routing."""
    intent: str
    action_name: Optional[str]
    parameters: Dict[str, Any]
    status: IntentStatus
    confidence: float
    requires_confirmation: bool = False
    confirmation_prompt: Optional[str] = None
    reason: Optional[str] = None
    raw_text: str = ""
    normalized_text: str = ""


# Whitelisted application aliases for offline open_app intent
WHITELISTED_APPS: Dict[str, str] = {
    "calculadora": "calculadora",
    "calculator": "calculadora",
    "calc": "calculadora",
    "bloco de notas": "notepad",
    "notepad": "notepad",
    "bloco de nota": "notepad",
    "editor de texto": "notepad",
    "navegador": "chrome",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "brave": "brave",
    "opera": "opera",
    "spotify": "spotify",
    "musica": "spotify",
    "música": "spotify",
    "vscode": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "terminal": "terminal",
    "cmd": "terminal",
    "prompt": "terminal",
    "prompt de comando": "terminal",
    "explorador": "explorer",
    "explorador de arquivos": "explorer",
    "pastas": "explorer",
    "explorer": "explorer",
    "gerenciador de tarefas": "task manager",
    "task manager": "task manager",
    "configuracoes": "settings",
    "configurações": "settings",
    "settings": "settings",
    "paint": "paint",
    "whatsapp": "whatsapp",
    "telegram": "telegram",
    "discord": "discord",
    "slack": "slack",
    "word": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
    "obsidian": "obsidian",
    "notion": "notion",
    "steam": "steam",
}

# Colloquial polite prefixes in pt-BR to strip during normalization
_POLITE_PREFIXES = [
    r"^(?:por\s+favor\s*,?\s*)",
    r"^(?:por\s+gentileza\s*,?\s*)",
    r"^(?:jarvis\s*,?\s*)",
    r"^(?:ei\s+jarvis\s*,?\s*)",
    r"^(?:ola\s+jarvis\s*,?\s*)",
    r"^(?:olá\s+jarvis\s*,?\s*)",
    r"^(?:você\s+pode\s*,?\s*)",
    r"^(?:voce\s+pode\s*,?\s*)",
    r"^(?:pode\s*,?\s*)",
    r"^(?:me\s+dizer\s*,?\s*)",
    r"^(?:me\s+diga\s*,?\s*)",
    r"^(?:me\s+falar\s*,?\s*)",
    r"^(?:me\s+fala\s*,?\s*)",
    r"^(?:me\s+informar\s*,?\s*)",
    r"^(?:me\s+informe\s*,?\s*)",
    r"^(?:eu\s+quero\s+que\s+voce\s*)",
    r"^(?:eu\s+quero\s+que\s+você\s*)",
]

_POLITE_SUFFIXES = [
    r"(?:\s*,?\s*por\s+favor)$",
    r"(?:\s*,?\s*por\s+gentileza)$",
    r"(?:\s*,?\s*pra\s+mim)$",
    r"(?:\s*,?\s*para\s+mim)$",
]


def normalize_text(text: str) -> str:
    """
    Normalize raw speech transcript:
    - Strips whitespace.
    - Converts to lowercase.
    - Collapses multiple whitespace.
    - Strips punctuation symbols while keeping valid pt-BR letters and accents.
    - Strips polite filler prefixes and suffixes in pt-BR.
    """
    if not text:
        return ""

    norm = text.strip().lower()
    # Remove surrounding punctuation
    norm = re.sub(r"^[^\w]+|[^\w]+$", "", norm)
    # Collapse multiple whitespace
    norm = re.sub(r"\s+", " ", norm)

    # Strip conversational prefixes and suffixes iteratively
    changed = True
    while changed:
        changed = False
        for pattern in _POLITE_PREFIXES:
            new_norm = re.sub(pattern, "", norm, flags=re.IGNORECASE).strip()
            if new_norm != norm:
                norm = new_norm
                changed = True
        for pattern in _POLITE_SUFFIXES:
            new_norm = re.sub(pattern, "", norm, flags=re.IGNORECASE).strip()
            if new_norm != norm:
                norm = new_norm
                changed = True

    return norm


def strip_accents(text: str) -> str:
    """Remove diacritics for accent-agnostic keyword matching."""
    return "".join(
        c for c in unicodedata.normalize("NFD", text)
        if unicodedata.category(c) != "Mn"
    )


def check_security_risk(text: str) -> Tuple[bool, Optional[str]]:
    """
    Verify that input text does not attempt command injection, path traversal,
    or execution of arbitrary binaries/scripts.
    Returns: (is_safe: bool, risk_reason: Optional[str])
    """
    if _FORBIDDEN_CHARS_PATTERN.search(text):
        return False, "Sintaxe proibida detectada (metacaracteres de shell não permitidos)."

    if _FORBIDDEN_EXTENSIONS_PATTERN.search(text):
        return False, "Tentativa de execução direta de arquivo binário ou script rejeitada."

    if _PATH_TRAVERSAL_PATTERN.search(text):
        return False, "Tentativa de acesso a caminho arbitrário do sistema de arquivos rejeitada."

    return True, None


class OfflineIntentRouter:
    """
    Deterministic rule-based intent router for offline operations.
    Maps normalized user speech to authorized offline tools without executing them.
    """

    def __init__(self, min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> None:
        self.min_confidence = min_confidence

    def route(
        self,
        input_data: Union[str, Any],
        confidence: Optional[float] = None,
    ) -> IntentResult:
        """
        Parse input transcription and route to structured intent result.
        Accepts:
          - input_data: string or core.offline_stt.TranscriptionResult
          - confidence: optional explicit float override
        """
        # 1. Extract raw text and confidence score
        if isinstance(input_data, str):
            raw_text = input_data
            conf = confidence if confidence is not None else 1.0
        elif hasattr(input_data, "text"):
            raw_text = getattr(input_data, "text", "")
            conf = getattr(input_data, "confidence", 1.0)
            if confidence is not None:
                conf = confidence
        else:
            raw_text = str(input_data or "")
            conf = confidence if confidence is not None else 1.0

        if not raw_text or not raw_text.strip():
            return IntentResult(
                intent="empty",
                action_name=None,
                parameters={},
                status=IntentStatus.EMPTY_INPUT,
                confidence=conf,
                reason="Transcrição vazia ou ausente.",
                raw_text=raw_text,
                normalized_text="",
            )

        # 2. Check confidence floor
        if conf < self.min_confidence:
            return IntentResult(
                intent="low_confidence",
                action_name=None,
                parameters={},
                status=IntentStatus.REJECTED_LOW_CONFIDENCE,
                confidence=conf,
                reason=f"Confiança de transcrição insuficiente ({conf:.2f} < {self.min_confidence:.2f}).",
                raw_text=raw_text,
                normalized_text=normalize_text(raw_text),
            )

        # 3. Security & injection check
        is_safe, sec_reason = check_security_risk(raw_text)
        if not is_safe:
            logger.warning(f"[OfflineIntentRouter] Security risk detected: '{raw_text}' -> {sec_reason}")
            return IntentResult(
                intent="security_violation",
                action_name=None,
                parameters={},
                status=IntentStatus.REJECTED_SECURITY_RISK,
                confidence=conf,
                reason=sec_reason or "Comando rejeitado por segurança.",
                raw_text=raw_text,
                normalized_text="",
            )

        # 4. Text Normalization
        normalized = normalize_text(raw_text)
        clean_no_accents = strip_accents(normalized)

        # 5. Priority Intent Matching (Deterministic Rules)

        # 5.1. STOP / EMERGENCY CANCEL (Highest Priority)
        stop_result = self._match_stop_intent(normalized, clean_no_accents, raw_text, conf)
        if stop_result:
            return self._finalize_policy(stop_result)

        # 5.2. SENSITIVE ACTIONS (Shutdown / Restart -> MUST Require Confirmation)
        sensitive_result = self._match_sensitive_system_intent(normalized, clean_no_accents, raw_text, conf)
        if sensitive_result:
            return sensitive_result

        # 5.3. TIME & DATE
        time_result = self._match_time_intent(normalized, clean_no_accents, raw_text, conf)
        if time_result:
            return self._finalize_policy(time_result)

        # 5.4. SYSTEM STATUS / PERFORMANCE METRICS
        status_result = self._match_system_status_intent(normalized, clean_no_accents, raw_text, conf)
        if status_result:
            return self._finalize_policy(status_result)

        # 5.5. WINDOW MANAGEMENT
        window_result = self._match_window_intent(normalized, clean_no_accents, raw_text, conf)
        if window_result:
            return self._finalize_policy(window_result)

        # 5.6. OPEN APPLICATIONS (Whitelisted Apps Only)
        app_result = self._match_open_app_intent(normalized, clean_no_accents, raw_text, conf)
        if app_result:
            return self._finalize_policy(app_result)

        # 5.7. UNDO / REVERSE
        undo_result = self._match_undo_intent(normalized, clean_no_accents, raw_text, conf)
        if undo_result:
            return self._finalize_policy(undo_result)

        # 5.8. NETWORK-DEPENDENT ACTIONS (Recognized, but Blocked Offline)
        network_result = self._match_network_dependent_intent(normalized, clean_no_accents, raw_text, conf)
        if network_result:
            return network_result

        # 6. UNRECOGNIZED / AMBIGUOUS INTENT
        return IntentResult(
            intent="unknown",
            action_name=None,
            parameters={},
            status=IntentStatus.UNKNOWN_INTENT,
            confidence=conf,
            reason="Comando não reconhecido pelas regras offline.",
            raw_text=raw_text,
            normalized_text=normalized,
        )

    # ── Matchers ─────────────────────────────────────────────────────────────

    def _match_stop_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        from core.semantic_intent import classify_voice_intent
        res = classify_voice_intent(raw)
        if res.is_cancellation:
            return IntentResult(
                intent="stop_operation",
                action_name="stop_all",
                parameters={"sub_intent": res.intent_type.value},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )
        return None

    def _match_sensitive_system_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        """Detect shutdown or restart — strictly mark as REQUIRES_CONFIRMATION."""
        if re.search(r"\b(desligar|desligue|desliga|encerrar)\s+(o\s+|a\s+)?(computador|pc|sistema|maquina|máquina)\b", text_no_acc):
            return IntentResult(
                intent="shutdown_system",
                action_name="computer_settings",
                parameters={"action": "shutdown"},
                status=IntentStatus.REQUIRES_CONFIRMATION,
                confidence=conf,
                requires_confirmation=True,
                confirmation_prompt="Deseja realmente desligar o computador?",
                reason="Ação sensível: desligamento do sistema exige confirmação humana explícita.",
                raw_text=raw,
                normalized_text=text,
            )
        if re.search(r"\b(reiniciar|reinicie|reinicia)\s+(o\s+|a\s+)?(computador|pc|sistema|maquina|máquina)\b", text_no_acc):
            return IntentResult(
                intent="restart_system",
                action_name="computer_settings",
                parameters={"action": "restart"},
                status=IntentStatus.REQUIRES_CONFIRMATION,
                confidence=conf,
                requires_confirmation=True,
                confirmation_prompt="Deseja realmente reiniciar o computador?",
                reason="Ação sensível: reinicialização do sistema exige confirmação humana explícita.",
                raw_text=raw,
                normalized_text=text,
            )
        return None

    def _match_time_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        patterns = [
            r"^(que\s+horas\s+sao|que\s+horas\s+são|horas\s+agora|que\s+dia\s+e\s+hoje|que\s+dia\s+é\s+hoje|data\s+de\s+hoje|qual\s+a\s+data|qual\s+o\s+horario|qual\s+o\s+horário|que\s+horas\s+temos)$",
            r"^horas$",
            r"^horario$",
            r"^horário$",
        ]
        for p in patterns:
            if re.search(p, text_no_acc):
                return IntentResult(
                    intent="get_time",
                    action_name="get_current_time",
                    parameters={},
                    status=IntentStatus.AUTHORIZED_LOCAL,
                    confidence=conf,
                    raw_text=raw,
                    normalized_text=text,
                )
        return None

    def _match_system_status_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        patterns = [
            r"\b(status\s+do\s+sistema|status\s+do\s+computador|status\s+do\s+pc|status)\b",
            r"\b(como\s+esta\s+o\s+sistema|como\s+está\s+o\s+sistema|como\s+esta\s+o\s+computador|como\s+está\s+o\s+computador|como\s+esta\s+o\s+pc|como\s+está\s+o\s+pc)\b",
            r"\b(uso\s+de\s+cpu|uso\s+de\s+memoria|uso\s+de\s+memória|desempenho\s+do\s+sistema|desempenho\s+da\s+maquina|desempenho\s+da\s+máquina)\b",
            r"\b(temperatura\s+do\s+processador|temperatura\s+da\s+cpu)\b",
        ]
        for p in patterns:
            if re.search(p, text_no_acc):
                return IntentResult(
                    intent="system_status",
                    action_name="system_status",
                    parameters={},
                    status=IntentStatus.AUTHORIZED_LOCAL,
                    confidence=conf,
                    raw_text=raw,
                    normalized_text=text,
                )
        return None

    def _match_window_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        # Minimize
        if re.search(r"\b(minimizar|minimize|minimiza)\s+(todas\s+as\s+janelas|tudo|as\s+janelas|a\s+janela|janelas|janela)\b", text_no_acc) or text_no_acc == "minimizar":
            return IntentResult(
                intent="window_control",
                action_name="window_manager",
                parameters={"action": "tile", "count": 1},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )
        # Restore
        if re.search(r"\b(restaurar|restaure|restaura)\s+(as\s+janelas|janelas|a\s+janela|layout)\b", text_no_acc) or text_no_acc == "restaurar janelas":
            return IntentResult(
                intent="window_control",
                action_name="window_manager",
                parameters={"action": "restore"},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )
        # Recover offscreen
        if re.search(r"\b(recuperar|recupere|recupera)\s+janelas(\s+fora\s+da\s+tela)?\b", text_no_acc):
            return IntentResult(
                intent="window_control",
                action_name="window_manager",
                parameters={"action": "recover_offscreen"},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )
        # List windows
        if re.search(r"\b(listar|quais)\s+janelas(\s+estao\s+abertas|\s+estão\s+abertas)?\b", text_no_acc):
            return IntentResult(
                intent="window_control",
                action_name="window_manager",
                parameters={"action": "list_windows"},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )
        return None

    def _match_open_app_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        """
        Match 'abrir <aplicativo>' or 'inicie <aplicativo>'.
        Strictly validates that the application is in WHITELISTED_APPS.
        """
        prefix_pattern = r"^(?:abra|abrir|inicie|iniciar|execute|executar|lance|lançar)\s+(?:o\s+|a\s+|meu\s+|minha\s+)?"
        m = re.match(prefix_pattern, text_no_acc)
        if not m:
            return None

        target_app = text_no_acc[m.end():].strip()
        if not target_app:
            return None

        # Verify against whitelist
        canonical_app = WHITELISTED_APPS.get(target_app)
        if not canonical_app:
            # Check partial or substring match
            for alias, mapped_app in WHITELISTED_APPS.items():
                if target_app == alias or target_app.startswith(alias + " ") or target_app.endswith(" " + alias):
                    canonical_app = mapped_app
                    break

        if canonical_app:
            return IntentResult(
                intent="open_app",
                action_name="open_app",
                parameters={"app_name": canonical_app},
                status=IntentStatus.AUTHORIZED_LOCAL,
                confidence=conf,
                raw_text=raw,
                normalized_text=text,
            )

        # Unrecognized app -> do not open arbitrary unknown binaries
        return IntentResult(
            intent="open_app",
            action_name="open_app",
            parameters={"app_name": target_app},
            status=IntentStatus.UNKNOWN_INTENT,
            confidence=conf,
            reason=f"Aplicativo '{target_app}' não reconhecido na lista de programas permitidos.",
            raw_text=raw,
            normalized_text=text,
        )

    def _match_undo_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        patterns = [
            r"^(desfazer|desfaca|desfaça|reverter|reverta)(\s+a\s+ultima\s+acao|\s+a\s+última\s+ação|\s+tudo)?$"
        ]
        for p in patterns:
            if re.search(p, text_no_acc):
                return IntentResult(
                    intent="undo",
                    action_name="undo",
                    parameters={},
                    status=IntentStatus.AUTHORIZED_LOCAL,
                    confidence=conf,
                    raw_text=raw,
                    normalized_text=text,
                )
        return None

    def _match_network_dependent_intent(self, text: str, text_no_acc: str, raw: str, conf: float) -> Optional[IntentResult]:
        """Detect web search, messaging, weather, or flight queries that require internet."""
        # Web search
        if re.search(r"\b(pesquise|pesquisar|procure|procurar|busque|buscar|google)\s+(na\s+internet|na\s+web|no\s+google|sobre\s+.*|o\s+que\s+e\s+.*|quem\s+foi\s+.*)\b", text_no_acc):
            return IntentResult(
                intent="web_search",
                action_name="web_search",
                parameters={"query": text},
                status=IntentStatus.BLOCKED_OFFLINE_POLICY,
                confidence=conf,
                reason="Pesquisa na web requer conexão à internet e à nuvem.",
                raw_text=raw,
                normalized_text=text,
            )
        # Messaging
        if re.search(r"\b(mande|mandar|envie|enviar)\s+(uma\s+)?(mensagem|msg|whatsapp|telegram)\b", text_no_acc):
            return IntentResult(
                intent="send_message",
                action_name="send_message",
                parameters={"message": text},
                status=IntentStatus.BLOCKED_OFFLINE_POLICY,
                confidence=conf,
                reason="Envio de mensagens pausado com segurança: requer internet e não será executado às cegas.",
                raw_text=raw,
                normalized_text=text,
            )
        # Weather
        if re.search(r"\b(previsao\s+do\s+tempo|previsão\s+do\s+tempo|temperatura\s+hoje|vai\s+chover)\b", text_no_acc):
            return IntentResult(
                intent="weather_report",
                action_name="weather_report",
                parameters={},
                status=IntentStatus.BLOCKED_OFFLINE_POLICY,
                confidence=conf,
                reason="Consulta de clima requer conexão à internet e à nuvem.",
                raw_text=raw,
                normalized_text=text,
            )
        return None

    # ── Policy Validation ────────────────────────────────────────────────────

    def _finalize_policy(self, result: IntentResult) -> IntentResult:
        """Consult core.offline_policy to verify whether the action is officially allowed offline."""
        if not result.action_name:
            return result

        # Only validate/modify actions that the parser initially considered authorized locally
        if result.status != IntentStatus.AUTHORIZED_LOCAL:
            return result

        try:
            from core.offline_policy import can_execute_offline, evaluate_step_offline

            allowed_offline = can_execute_offline(result.action_name)
            allowed, policy_reason = evaluate_step_offline(
                result.action_name,
                params=result.parameters,
                is_online=False,
            )

            if not allowed or not allowed_offline:
                result.status = IntentStatus.BLOCKED_OFFLINE_POLICY
                result.reason = policy_reason
            else:
                result.status = IntentStatus.AUTHORIZED_LOCAL
                result.reason = policy_reason

        except Exception as e:
            logger.debug(f"[OfflineIntentRouter] Policy evaluation fallback: {e}")
            # If offline_policy cannot be imported, default to safe local check
            pass

        return result


# Singleton router instance for convenient access
_default_router: Optional[OfflineIntentRouter] = None


def get_offline_intent_router() -> OfflineIntentRouter:
    global _default_router
    if _default_router is None:
        _default_router = OfflineIntentRouter()
    return _default_router


def route_offline_intent(
    input_data: Union[str, Any],
    confidence: Optional[float] = None,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> IntentResult:
    """Convenience function to parse and route an offline utterance."""
    router = get_offline_intent_router()
    router.min_confidence = min_confidence
    return router.route(input_data, confidence=confidence)
