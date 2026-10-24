"""
core/semantic_intent.py — Centralized Semantic Voice Intent Classifier for JARVIS Mark LV.

Differentiates:
1. SPEECH_INTERRUPT: Halt current voice playback (SAPI5 or Gemini Live audio),
   without terminating background tasks or shutting down the assistant.
2. TASK_CANCEL: Cancel a specific active task, without cancelling unrelated tasks.
3. TASK_PAUSE: Pause an active task.
4. TASK_RESUME: Resume a paused task.
5. EMERGENCY_STOP: Halt everything immediately (audio + active/pending tasks).
6. SYSTEM_SHUTDOWN: System shutdown request (strictly gated by confirmation).
7. SYSTEM_RESTART: System restart request (strictly gated by confirmation).
8. CONVERSATIONAL: Utterances containing stop/cancel words in non-imperative, negated,
   meta-linguistic, conditional, or prepositional contexts. These must NEVER interrupt.
"""

from __future__ import annotations

import enum
import re
import unicodedata
from dataclasses import dataclass
from typing import Optional


class VoiceIntentType(str, enum.Enum):
    SPEECH_INTERRUPT = "speech_interrupt"  # Interrompe apenas a fala atual
    TASK_CANCEL = "task_cancel"            # Cancela a tarefa ativa específica
    TASK_PAUSE = "task_pause"              # Pausa a tarefa ativa
    TASK_RESUME = "task_resume"            # Retoma a tarefa pausada
    EMERGENCY_STOP = "emergency_stop"      # Parada geral (fala + todas as tarefas)
    SYSTEM_SHUTDOWN = "system_shutdown"    # Desligamento (exige confirmação)
    SYSTEM_RESTART = "system_restart"      # Reinicialização (exige confirmação)
    CONVERSATIONAL = "conversational"      # Fala natural / não imperativa / sem ação


@dataclass
class VoiceIntentResult:
    intent_type: VoiceIntentType
    confidence: float
    raw_text: str
    normalized_text: str
    reason: str = ""
    target_action: Optional[str] = None
    requires_confirmation: bool = False
    confirmation_prompt: Optional[str] = None

    @property
    def is_cancellation(self) -> bool:
        """True only if this represents an actionable stop/cancel command (speech, task, or emergency)."""
        return self.intent_type in (
            VoiceIntentType.SPEECH_INTERRUPT,
            VoiceIntentType.TASK_CANCEL,
            VoiceIntentType.EMERGENCY_STOP,
        )

    @property
    def is_speech_interrupt_only(self) -> bool:
        return self.intent_type == VoiceIntentType.SPEECH_INTERRUPT

    @property
    def is_task_cancel_only(self) -> bool:
        return self.intent_type == VoiceIntentType.TASK_CANCEL

    @property
    def is_emergency_stop(self) -> bool:
        return self.intent_type == VoiceIntentType.EMERGENCY_STOP


def strip_accents(text: str) -> str:
    """Remove diacritics for accent-agnostic keyword matching."""
    return "".join(
        c for c in unicodedata.normalize("NFD", text)
        if unicodedata.category(c) != "Mn"
    )


# Colloquial polite / address prefixes in pt-BR
_POLITE_PREFIX_PATTERN = re.compile(
    r"^(?:por\s+favor\s*,?\s*|por\s+gentileza\s*,?\s*|"
    r"jarvis\s*,?\s*|ei\s+jarvis\s*,?\s*|ola\s+jarvis\s*,?\s*|"
    r"olá\s+jarvis\s*,?\s*|ok\s+jarvis\s*,?\s*|ei\s*,?\s*|atenção\s*,?\s*|"
    r"olha\s+aqui\s*,?\s*|então\s*,?\s*)",
    re.IGNORECASE,
)

# Colloquial polite suffixes
_POLITE_SUFFIX_PATTERN = re.compile(
    r"(?:\s*,?\s*por\s+favor|\s*,?\s*por\s+gentileza|\s*,?\s*jarvis|\s*,?\s*imediatamente|\s*,?\s*agora)$",
    re.IGNORECASE,
)

# Negation pattern: matches negation marker followed by a stop verb within ~0-6 words
_NEGATION_PATTERN = re.compile(
    r"\b(n[aã]o|nunca|jamais|nem|sem|evit(?:e|ar)|ao\s+inv[eé]s\s+de|em\s+vez\s+de)\s+"
    r"(?:(?:\w+)\s+){0,6}?"
    r"(?:par(?:e|a|ar|am|e[ií])|cancel(?:a|e|ar|am|ou)|interromp(?:a|er|am|e)|abort(?:a|e|ar|am))\b",
    re.IGNORECASE,
)

# Meta-linguistic mentions (talking about the word itself)
_META_PATTERN = re.compile(
    r"\b(?:a\s+palavra|o\s+termo|a\s+express[aã]o|o\s+verbo|o\s+exemplo|dizer|disse|falou)\s+"
    r"(?:pare|para|parar|cancela|cancele|cancelar|interrompa|interromper)\b",
    re.IGNORECASE,
)

# Non-imperative / conversational statements, subordinate clauses, inquiries
_NON_IMPERATIVE_PATTERNS = [
    re.compile(r"\b(?:estou\s+)?pensando\s+em\s+(?:parar|cancelar|interromper)\b", re.IGNORECASE),
    re.compile(r"\b(?:gosto|gostei|gostamos)\s+(?:de|quando)\s+(?:parar|param|cancelar|cancelam)\b", re.IGNORECASE),
    re.compile(r"\b(?:quero|gostaria\s+de|queria)\s+entender\s+por\s+que\b", re.IGNORECASE),
    re.compile(r"\bpor\s+que\s+(?:voc[eê]\s+)?(?:interrompe|para|cancela)\b", re.IGNORECASE),
    re.compile(r"\bquando\s+falo\s+sobre\s+(?:cancelamento|parar|cancelar)\b", re.IGNORECASE),
    re.compile(r"\b(?:falar|conversar|discutir)\s+sobre\s+(?:cancelamento|parar|cancelar)\b", re.IGNORECASE),
    re.compile(r"\b(?:sistemas|computadores|m[aá]quinas|carros|processos|pessoas|eles)\s+(?:param|cancelam)\b", re.IGNORECASE),
    re.compile(r"\b(?:ele|ela|algu[eé]m|voc[eê])\s+decidiu\s+(?:parar|cancelar)\b", re.IGNORECASE),
    re.compile(r"\b(?:se\s+voc[eê]|antes\s+de|depois\s+de)\s+(?:parar|cancelar|interromper)\b", re.IGNORECASE),
    re.compile(r"\bvoc[eê]\s+pode\s+parar\s+de\s+.*\bquando\s+eu\s+pedir\b", re.IGNORECASE),
]


def classify_voice_intent(text: str) -> VoiceIntentResult:
    """Classifies user voice utterance into fine-grained operational intents.

    Guarantees:
    - Negated or conversational utterances containing stop words are classified as CONVERSATIONAL.
    - Explicit imperative stop words during speech/tasks trigger appropriate cancellation.
    - Prepositional usages of 'para' are safely classified as CONVERSATIONAL.
    - Sensitive operations (shutdown/restart) require explicit confirmation.
    """
    if not text or not text.strip():
        return VoiceIntentResult(
            intent_type=VoiceIntentType.CONVERSATIONAL,
            confidence=0.0,
            raw_text=text or "",
            normalized_text="",
            reason="Texto vazio",
        )

    raw = text.strip()
    norm = raw.lower()
    norm = re.sub(r"\bpar[eé]\b", "pare", norm)
    clean = re.sub(r"[^\w\s]", " ", norm)
    clean = re.sub(r"\s+", " ", clean).strip()
    clean_no_acc = strip_accents(clean)

    # 1. Strip polite prefixes and suffixes for core matching
    clean_core = _POLITE_PREFIX_PATTERN.sub("", clean).strip()
    clean_core = _POLITE_SUFFIX_PATTERN.sub("", clean_core).strip()
    clean_core_no_acc = strip_accents(clean_core)

    # 2. Negation Check: "não quero que você pare", "não cancele", "sem parar", "nunca pare", etc.
    if _NEGATION_PATTERN.search(clean):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.CONVERSATIONAL,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            reason="Negação explícita de comando de parada",
        )

    # 3. Meta-linguistic mentions: "a palavra pare", "o termo cancela"
    if _META_PATTERN.search(clean):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.CONVERSATIONAL,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            reason="Menção metalinguística à palavra de parada",
        )

    # 4. Non-imperative / conversational statements & subordinate clauses
    for nip in _NON_IMPERATIVE_PATTERNS:
        if nip.search(clean):
            return VoiceIntentResult(
                intent_type=VoiceIntentType.CONVERSATIONAL,
                confidence=1.0,
                raw_text=raw,
                normalized_text=clean,
                reason="Contexto conversacional ou não-imperativo",
            )

    # 5. Sensitive system operations (Shutdown / Restart -> MUST Require Confirmation)
    if re.search(r"\b(desligar|desligue|desliga|encerrar)\s+(o\s+|a\s+)?(computador|pc|sistema|maquina|máquina)\b", clean_no_acc):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.SYSTEM_SHUTDOWN,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            target_action="computer_settings",
            requires_confirmation=True,
            confirmation_prompt="Deseja realmente desligar o computador?",
            reason="Ação sensível: desligamento do computador",
        )
    if re.search(r"\b(reiniciar|reinicie|reinicia)\s+(o\s+|a\s+)?(computador|pc|sistema|maquina|máquina)\b", clean_no_acc):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.SYSTEM_RESTART,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            target_action="computer_settings",
            requires_confirmation=True,
            confirmation_prompt="Deseja realmente reiniciar o computador?",
            reason="Ação sensível: reinicialização do computador",
        )

    # 6. Task Pause & Resume
    if re.search(r"\b(pausar|pause|pausa)\s+(a\s+)?(tarefa|opera[cç][aã]o|execu[cç][aã]o)\b", clean_no_acc) or clean_core in ("pausa", "pause", "pausar"):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.TASK_PAUSE,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            reason="Pausa de tarefa solicitada",
        )
    if re.search(r"\b(retomar|retome|retoma|continuar|continue)\s+(a\s+)?(tarefa|opera[cç][aã]o|execu[cç][aã]o)\b", clean_no_acc) or clean_core in ("retoma", "retome", "retomar", "continuar"):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.TASK_RESUME,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            reason="Retomada de tarefa solicitada",
        )

    # 7. Emergency Stop (stop_all: audio + all active/pending tasks)
    if (
        re.search(r"\b(para|pare|parar|cancela|cancele|cancelar|aborta|aborte|abortar)\s+tudo\b", clean_no_acc)
        or re.search(r"\bparada\s+de\s+emerg[eê]ncia\b", clean)
        or clean_core_no_acc in ("emergencia", "parar tudo", "cancela tudo", "cancelar tudo", "aborta tudo", "abortar tudo", "para tudo", "pare tudo")
    ):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.EMERGENCY_STOP,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            target_action="stop_all",
            reason="Comando explícito de parada de emergência geral",
        )

    # 8. Task Cancel (cancel active task without aborting unrelated background tasks)
    task_cancel_patterns = [
        r"\b(cancela|cancele|cancelar|aborta|aborte|abortar)\s+(a\s+|essa\s+|esta\s+)?(tarefa|opera[cç][aã]o|a[cç][aã]o|execu[cç][aã]o|executar|processo|download|envio)\b",
        r"\b(pare|para|parar)\s+(a\s+|de\s+)?(execu[cç][aã]o|executar|tarefa|a[cç][aã]o|opera[cç][aã]o|script)\b",
        r"\b(cancela|cancele|cancelar)\s+essa\s+a[cç][aã]o\b",
        r"\b(cancela|cancele|cancelar)\s+isso\b",
        r"\b(pare|para|parar)\s+com\s+isso\b",
        r"\b(aborta|aborte|abortar)\s+(a\s+opera[cç][aã]o|a\s+tarefa|a\s+a[cç][aã]o)\b",
    ]
    for tcp in task_cancel_patterns:
        if re.search(tcp, clean):
            return VoiceIntentResult(
                intent_type=VoiceIntentType.TASK_CANCEL,
                confidence=1.0,
                raw_text=raw,
                normalized_text=clean,
                target_action="cancel_task",
                reason="Cancelamento de tarefa ativa específica",
            )

    # 9. Speech Interrupt (stop current voice playback / response)
    speech_patterns = [
        r"\b(pare|para|parar)\s+de\s+(falar|contar|responder|tocar|ler)\b",
        r"\b(cancele|cancela|cancelar)\s+(essa\s+|esta\s+|a\s+)?(fala|resposta|leitura)\b",
        r"\b(interrompa|interromper)\s+(sua\s+|a\s+)?(resposta|fala)\b",
        r"\binterrompa(\s+agora|\s+sua\s+resposta|\s+a\s+resposta)?\b",
        r"\bcala(\s+(a|essa))?\s+boca\b",
        r"\b(sil[eê]ncio|fique\s+em\s+sil[eê]ncio|fa[cç]a\s+sil[eê]ncio)\b",
        r"\b(chega|j[aá]\s+chega|chega\s+disso|chega\s+jarvis)\b",
        r"\b(basta)\b",
        r"\b(espera|espere|espera\s+a[ií])\b",
        r"\b(stop|halt)\b",
        r"\b(pare|para)\s+(agora|j[aá]|imediatamente|a[ií])\b",
        r"\bpare\b",
    ]
    for sp in speech_patterns:
        if re.search(sp, clean_core) or re.search(sp, clean):
            return VoiceIntentResult(
                intent_type=VoiceIntentType.SPEECH_INTERRUPT,
                confidence=1.0,
                raw_text=raw,
                normalized_text=clean,
                target_action="interrupt",
                reason="Comando explícito de interrupção de fala",
            )

    # 10. Standalone imperative verbs 'pare', 'parar', 'cancela', 'cancelar', 'aborta', 'abortar'
    if clean_core_no_acc in ("pare", "parar", "cancela", "cancelar", "aborta", "abortar"):
        return VoiceIntentResult(
            intent_type=VoiceIntentType.SPEECH_INTERRUPT,
            confidence=1.0,
            raw_text=raw,
            normalized_text=clean,
            target_action="interrupt",
            reason="Comando imperativo isolado",
        )

    # 11. Preposition & Destination Safety for 'para' / 'pará'
    # In Portuguese, imperative 'para' only occurs standalone or followed by 'tudo/de/com/agora/já' (handled above).
    # If followed by an article, pronoun, or noun ('para a pasta', 'para você', 'para São Paulo'), it is prepositional.
    tokens = clean.split()
    for idx, token in enumerate(tokens):
        if token in ("para", "pará"):
            remaining = [t for t in tokens[idx + 1:] if t not in {"jarvis", "por", "favor", "ei", "oh", "ok"}]
            if not remaining:
                prev = [t for t in tokens[:idx] if t not in {"jarvis", "por", "favor", "ei", "oh", "ok"}]
                if prev:
                    last_prev = prev[-1]
                    if last_prev in {
                        "copie", "copiar", "copia", "mande", "mandar", "manda",
                        "envie", "enviar", "envia", "anote", "anotar", "anota",
                        "levar", "leve", "leva", "olhe", "olhar", "olha",
                        "mudar", "mude", "muda", "ir", "vai", "vá", "passagem",
                        "passagens", "é", "era", "foi", "ser", "seria", "serve",
                        "bom", "ruim", "de", "o", "a", "os", "as", "ao", "aos",
                        "do", "da", "dos", "das", "no", "na", "nos", "nas", "em", "para"
                    }:
                        continue
                return VoiceIntentResult(
                    intent_type=VoiceIntentType.SPEECH_INTERRUPT,
                    confidence=1.0,
                    raw_text=raw,
                    normalized_text=clean,
                    target_action="interrupt",
                    reason="Imperativo 'para' isolado",
                )

    return VoiceIntentResult(
        intent_type=VoiceIntentType.CONVERSATIONAL,
        confidence=0.0,
        raw_text=raw,
        normalized_text=clean,
        reason="Nenhum padrão imperativo correspondido",
    )
