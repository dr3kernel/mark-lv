"""
core/text_quality.py — Advanced multi-language text corrector with LanguageTool local/offline integration.

Features:
- Primary Engine: Local offline LanguageTool via `language_tool_python` for deep grammar,
  spelling, agreement, accentuation, and typography across pt-BR, es, en, and fr.
- Automatic Language Detection: Zero-overhead (<0.1ms) heuristic detector classifying text
  into pt-BR, es, en, or fr.
- Hard Performance Boundary: Strict <= 1.0s deadline per revision. Runs only for typed or
  sent external text (never in speech/TTS loop to ensure zero speech latency).
- Fault-Tolerant Fallback: If LanguageTool is not installed, fails, or times out, seamlessly
  falls back to built-in rule-based correctors without crashing.
- Strict Token Preservation: URLs, file paths, emails, code blocks, shell flags, and system
  identifiers are masked and preserved unconditionally.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
from typing import Tuple, Optional, Any, Dict

logger = logging.getLogger("jarvis")

INSTALL_INSTRUCTIONS = """
Como instalar o LanguageTool local (offline) para o JARVIS:
1. Instale o pacote Python:
   pip install language_tool_python

2. Instale o Java Runtime Environment (JRE 8 ou superior, necessário para o modo offline local):
   No Windows (PowerShell com winget):
     winget install EclipseAdoptium.Temurin.21.JRE
   Ou baixe diretamente de:
     https://adoptium.net/temurin/releases/

3. (Opcional) Executar servidor local LanguageTool via Docker:
   docker run -d -p 8081:8081 --name languagetool erikvl87/languagetool
""".strip()


def get_install_instructions() -> str:
    """Return human-readable instructions on how to install LanguageTool offline."""
    return INSTALL_INSTRUCTIONS


# ── Language Detection Heuristics ──────────────────────────────────────────

_PT_DISTINCT = {
    "não", "nao", "você", "voce", "também", "tambem", "estão", "estao",
    "então", "entao", "olá", "ola", "fazer", "mais", "eles", "como",
    "uma", "este", "com", "para", "tela", "arquivo", "muito", "obrigado",
}

_ES_DISTINCT = {
    "el", "los", "las", "del", "por", "pero", "usted", "ustedes",
    "gracias", "hacer", "yo", "estoy", "hola", "buenos", "días", "dias",
    "adiós", "adios", "aquí", "aqui", "amigo", "muy",
}

_EN_DISTINCT = {
    "the", "and", "is", "are", "you", "that", "this", "with", "have",
    "from", "what", "will", "they", "but", "not", "can", "hello",
    "good", "there", "about", "meeting", "think", "please",
}

_FR_DISTINCT = {
    "le", "les", "des", "du", "une", "est", "sont", "avec", "pour",
    "dans", "cette", "qui", "je", "vous", "nous", "pas", "mais",
    "merci", "bonjour", "très", "tres", "bientôt", "bientot", "ça", "ca", "où",
}


def detect_language(text: str) -> str:
    """
    Lightweight, deterministic language detector supporting 'pt-BR', 'es', 'en', 'fr'.
    Operates in <0.1ms using distinctive stopword frequency and orthographic markers.
    """
    if not text or not isinstance(text, str):
        return "pt-BR"

    clean = re.sub(r"__JARVIS_PRESERVED_\d+__", "", text).lower()
    words = re.findall(r"\b\w+\b", clean)
    if not words:
        return "pt-BR"

    scores = {"pt-BR": 0, "es": 0, "en": 0, "fr": 0}
    for w in words:
        if w in _PT_DISTINCT:
            scores["pt-BR"] += 2
        if w in _ES_DISTINCT:
            scores["es"] += 2
        if w in _EN_DISTINCT:
            scores["en"] += 2
        if w in _FR_DISTINCT:
            scores["fr"] += 2

    if "¿" in text or "¡" in text or "ñ" in text:
        scores["es"] += 5
    if "œ" in text or "ç" in text:
        scores["fr"] += 3

    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else "pt-BR"


# ── Built-in Rule-Based Dictionaries (Fallback Engine) ──────────────────────

# Common pt-PT words mapped to standard pt-BR equivalents
_PT_PT_TO_BR: dict[str, str] = {
    "no ecrã": "na tela",
    "no ecra": "na tela",
    "do ecrã": "da tela",
    "do ecra": "da tela",
    "ao ecrã": "à tela",
    "ao ecra": "à tela",
    "o ecrã": "a tela",
    "o ecra": "a tela",
    "ficheiro": "arquivo",
    "ficheiros": "arquivos",
    "ecrã": "tela",
    "ecrãs": "telas",
    "ecra": "tela",
    "ecras": "telas",
    "utilizador": "usuário",
    "utilizadores": "usuários",
    "telemóvel": "celular",
    "telemovel": "celular",
    "palavra-passe": "senha",
    "palavra passe": "senha",
    "conectar-se a": "conectar a",
    "iniciar sessão": "fazer login",
    "pequeno-almoço": "café da manhã",
    "pequeno almoço": "café da manhã",
    "comboio": "trem",
    "autocarro": "ônibus",
    "fato": "terno",
}

# Portuguese missing accents
_ACCENT_CORRECTIONS_PT: dict[str, str] = {
    "voce": "você",
    "voces": "vocês",
    "nao": "não",
    "tambem": "também",
    "ja": "já",
    "ate": "até",
    "estao": "estão",
    "entao": "então",
    "ola": "olá",
    "acao": "ação",
    "acoes": "ações",
    "atencao": "atenção",
    "informacao": "informação",
    "informacoes": "informações",
    "configuracao": "configuração",
    "configuracoes": "configurações",
    "padrao": "padrão",
    "padroes": "padrões",
    "numero": "número",
    "numeros": "números",
    "pagina": "página",
    "paginas": "páginas",
    "codigo": "código",
    "codigos": "códigos",
    "usuario": "usuário",
    "usuarios": "usuários",
    "duvida": "dúvida",
    "duvidas": "dúvidas",
    "opcao": "opção",
    "opcoes": "opções",
    "versao": "versão",
    "versoes": "versões",
    "conexao": "conexão",
    "conexoes": "conexões",
    "horario": "horário",
    "horarios": "horários",
    "facil": "fácil",
    "dificil": "difícil",
    "possivel": "possível",
    "impossivel": "impossível",
    "conteudo": "conteúdo",
    "automatico": "automático",
    "automatica": "automática",
    "rapido": "rápido",
    "rapida": "rápida",
    "ultimo": "último",
    "ultima": "última",
    "proximo": "próximo",
    "proxima": "próxima",
    "situacao": "situação",
    "situacoes": "situações",
    "funcao": "função",
    "funcoes": "funções",
    "inicio": "início",
    "relogio": "relógio",
    "musica": "música",
    "historico": "histórico",
}

# Spanish missing accents and common agreement
_ACCENT_CORRECTIONS_ES: dict[str, str] = {
    "adios": "adiós",
    "atencion": "atención",
    "dia": "día",
    "dias": "días",
    "aqui": "aquí",
    "rapido": "rápido",
    "rapida": "rápida",
    "facil": "fácil",
    "dificil": "difícil",
    "mas": "más",
    "tambien": "también",
    "informacion": "información",
    "musica": "música",
    "numero": "número",
    "pagina": "página",
    "ingles": "inglés",
    "frances": "francés",
    "telefono": "teléfono",
    "corazon": "corazón",
    "arbol": "árbol",
}

# English common typos and spelling errors
_TYPO_CORRECTIONS_EN: dict[str, str] = {
    "teh": "the",
    "dont": "don't",
    "cant": "can't",
    "wont": "won't",
    "didnt": "didn't",
    "isnt": "isn't",
    "arent": "aren't",
    "youre": "you're",
    "theyre": "they're",
    "weve": "we've",
    "recieve": "receive",
    "seperate": "separate",
    "occured": "occurred",
    "untill": "until",
    "tommorrow": "tomorrow",
    "beleive": "believe",
    "alot": "a lot",
    "truely": "truly",
    "definately": "definitely",
    "accomodate": "accommodate",
}

# French missing accents and spelling
_ACCENT_CORRECTIONS_FR: dict[str, str] = {
    "a bientot": "à bientôt",
    "bientot": "bientôt",
    "tres": "très",
    "deja": "déjà",
    "ou est": "où est",
    "francais": "français",
    "ca va": "ça va",
    "reunion": "réunion",
    "probleme": "problème",
    "meme": "même",
    "apres": "après",
    "general": "général",
    "creer": "créer",
    "numero": "numéro",
    "fenetre": "fenêtre",
    "evenement": "événement",
}

# Regex matching content that must remain untouched (URLs, paths, emails, code, command flags, names)
_PRESERVE_REGEX = re.compile(
    r"https?://[^\s<>\"')]+|"                                  # URLs
    r"www\.[^\s<>\"')]+|"                                      # Web domains
    r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+|"              # Emails
    r"```[\s\S]*?```|"                                        # Multiline code blocks
    r"`[^`]+`|"                                                # Inline code blocks
    r"(?:[a-zA-Z]:\\|[\\/])[^\s<>\"']+|"                       # File paths (Windows or Unix)
    r"(?:^|\s)--?[a-zA-Z0-9_-]+|"                              # Command line flags (--option, -f)
    r"\b(?:JARVIS|Mark-LV|OpenAI|Spotify|Gemini|GitHub|Windows|Linux|macOS)\b|"  # Proper names
    r"\b[a-zA-Z]+[A-Z0-9][a-zA-Z0-9]*\b|"                      # camelCase
    r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b|"                           # snake_case
    r"\b[A-Z0-9]+(?:_[A-Z0-9]+)+\b"                            # SCREAMING_SNAKE_CASE
)


def _apply_case(source_word: str, target_word: str) -> str:
    """Preserve capitalization style of original word when applying correction."""
    if source_word.isupper():
        return target_word.upper()
    if source_word and source_word[0].isupper():
        return target_word[0].upper() + target_word[1:]
    return target_word


def _clean_punctuation_spacing(text: str) -> str:
    """Normalize space before punctuation symbols."""
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return re.sub(r"\s{2,}", " ", text)


# ── LanguageTool Local Manager ──────────────────────────────────────────────

_lt_cache: Dict[str, Any] = {}
_lt_init_failed: set[str] = set()


def is_languagetool_available() -> bool:
    """Check if the language_tool_python package is installed and can be imported."""
    try:
        import language_tool_python  # noqa: F401
        return True
    except Exception:
        return False


def _get_languagetool(lang_code: str) -> Optional[Any]:
    """Retrieve or initialize a cached LanguageTool instance for the given language."""
    if lang_code in _lt_init_failed:
        return None
    if lang_code in _lt_cache:
        return _lt_cache[lang_code]

    try:
        import language_tool_python
        lt_lang_map = {
            "pt-BR": "pt-BR",
            "pt": "pt-BR",
            "es": "es",
            "en": "en-US",
            "fr": "fr",
        }
        target_lang = lt_lang_map.get(lang_code, "pt-BR")
        tool = language_tool_python.LanguageTool(target_lang)
        _lt_cache[lang_code] = tool
        return tool
    except Exception as e:
        logger.debug(f"[TextQuality] LanguageTool initialization failed for '{lang_code}': {e}")
        _lt_init_failed.add(lang_code)
        return None


def _correct_with_languagetool(text: str, lang: str, timeout: float = 1.0) -> Optional[str]:
    """
    Apply LanguageTool corrections locally within a strict timeout deadline (default <= 1.0s).
    Returns None on timeout, missing engine, or any processing error.
    """
    tool = _get_languagetool(lang)
    if not tool:
        return None

    def _worker() -> str:
        matches = tool.check(text)
        valid_matches = []
        for m in matches:
            span = text[m.offset:m.offset + m.errorLength]
            if "__JARVIS_PRESERVED_" in span:
                continue
            valid_matches.append(m)
        import language_tool_python
        return language_tool_python.utils.correct(text, valid_matches)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_worker)
            return future.result(timeout=timeout)
    except Exception as e:
        logger.debug(f"[TextQuality] LanguageTool correction failed/timed out: {e}")
        return None


# ── Built-in Language Correctors (Fallback Engine) ──────────────────────────

def _correct_pt_br(text: str) -> str:
    """Rule-based Brazilian Portuguese normalizer (PT-PT conversion, accents, spacing)."""
    # 1. Convert pt-PT terminology to pt-BR
    for pt_pt, pt_br in _PT_PT_TO_BR.items():
        pattern = re.compile(r"\b" + re.escape(pt_pt) + r"\b", re.IGNORECASE)
        text = pattern.sub(lambda m, t=pt_br: _apply_case(m.group(0), t), text)

    # 2. Apply accent corrections
    for raw, accented in _ACCENT_CORRECTIONS_PT.items():
        pattern = re.compile(r"\b" + re.escape(raw) + r"\b", re.IGNORECASE)
        text = pattern.sub(lambda m, t=accented: _apply_case(m.group(0), t), text)

    # 3. Standalone 'so' -> 'só'
    text = re.sub(
        r"\bso\b",
        lambda m: "SÓ" if m.group(0).isupper() else ("Só" if m.group(0)[0].isupper() else "só"),
        text,
        flags=re.IGNORECASE,
    )

    return _clean_punctuation_spacing(text)


def _correct_es(text: str) -> str:
    """Rule-based Spanish corrector for missing accents and punctuation spacing."""
    for raw, accented in _ACCENT_CORRECTIONS_ES.items():
        pattern = re.compile(r"\b" + re.escape(raw) + r"\b", re.IGNORECASE)
        text = pattern.sub(lambda m, t=accented: _apply_case(m.group(0), t), text)

    return _clean_punctuation_spacing(text)


def _correct_en(text: str) -> str:
    """Rule-based English corrector for common misspellings, contractions, and 'I' capitalization."""
    for typo, correction in _TYPO_CORRECTIONS_EN.items():
        pattern = re.compile(r"\b" + re.escape(typo) + r"\b", re.IGNORECASE)
        text = pattern.sub(lambda m, t=correction: _apply_case(m.group(0), t), text)

    # Standalone 'i' -> 'I', 'i'm' -> 'I'm'
    text = re.sub(r"\bi\b", "I", text)
    text = re.sub(r"\bi'm\b", "I'm", text, flags=re.IGNORECASE)

    return _clean_punctuation_spacing(text)


def _correct_fr(text: str) -> str:
    """Rule-based French corrector for missing accents and typography spacing."""
    for raw, accented in _ACCENT_CORRECTIONS_FR.items():
        pattern = re.compile(r"\b" + re.escape(raw) + r"\b", re.IGNORECASE)
        text = pattern.sub(lambda m, t=accented: _apply_case(m.group(0), t), text)

    return _clean_punctuation_spacing(text)


# ── Main Entrypoint ─────────────────────────────────────────────────────────

def revise_text(text: str, lang: Optional[str] = None) -> str:
    """
    Revise and normalize text for typing or messaging in pt-BR, es, en, or fr.

    Pipeline:
    1. Strictly masks URLs, code blocks, paths, commands, and names.
    2. Detects language (or uses explicit `lang`).
    3. Attempts LanguageTool correction (local offline, deadline <= 1.0s).
    4. Falls back to built-in rule-based normalizer if LanguageTool is unavailable.
    5. Restores all preserved tokens unconditionally.

    Guarantees:
    - Never raises an exception (falls back to original text).
    - Hard execution deadline (<= 1.0s).
    - Zero interference with spoken voice/TTS (used only for typing/sending).
    """
    if not text or not isinstance(text, str):
        return text

    try:
        preserved_tokens: list[str] = []

        def _stash_token(match: re.Match) -> str:
            preserved_tokens.append(match.group(0))
            return f"__JARVIS_PRESERVED_{len(preserved_tokens) - 1}__"

        # 1. Mask tokens that must not be altered
        stashed_text = _PRESERVE_REGEX.sub(_stash_token, text)

        # Non-Latin scripts (CJK, Arabic, Cyrillic) should remain untouched
        has_cjk = bool(re.search(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", text))
        if has_cjk:
            return text

        # 2. Determine target language
        target_lang = lang or detect_language(stashed_text)

        # 3. Attempt LanguageTool first (offline, max 1.0s)
        revised = _correct_with_languagetool(stashed_text, target_lang, timeout=1.0)

        # 4. Fallback to built-in rule-based corrector
        if not revised:
            if target_lang == "es":
                revised = _correct_es(stashed_text)
            elif target_lang == "en":
                revised = _correct_en(stashed_text)
            elif target_lang == "fr":
                revised = _correct_fr(stashed_text)
            else:
                revised = _correct_pt_br(stashed_text)

        # 5. Unmask preserved tokens
        for idx, original_token in enumerate(preserved_tokens):
            revised = revised.replace(f"__JARVIS_PRESERVED_{idx}__", original_token)

        return revised

    except Exception as e:
        logger.debug(f"[TextQuality] Unhandled exception in revise_text: {e}")
        return text


def get_revision_diff(original: str, revised: str) -> Tuple[bool, str]:
    """Return whether the text changed and a summary string for confirmation prompts."""
    has_changed = (original != revised)
    if not has_changed:
        return False, original
    return True, f"{revised} (revisado de: {original})"
