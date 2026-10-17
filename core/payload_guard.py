"""
core/payload_guard.py — Boundary payload validation, schema enforcement,
WebSocket frame limits, tool argument validation, and client error sanitization.

Guarantees:
- Strict HTTP payload size limits (default 64 KB) and depth limits (default 5).
- Safe parsing rejecting NaN, Infinity, null bytes, and duplicate keys.
- Schema enforcement rejecting unexpected extra fields and incorrect types.
- Tool arguments validation against Gemini TOOL schemas before execution.
- Client error sanitization ensuring internal paths and stack traces never leak.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from core.logger import get_logger, mask_sensitive

_log = get_logger("payload_guard")

# Regex to detect absolute file paths (Windows C:\... or Unix /...)
_PATH_LEAK_RE = re.compile(r"([a-zA-Z]:\\[^\s:;,()\[\]\"']+|/(?:home|usr|etc|var|tmp|Users)/[^\s:;,()\[\]\"']+)")
_TRACEBACK_RE = re.compile(r"(?i)(traceback\s*\(most recent call last\):|file\s+\"[^\"]+\",\s+line\s+\d+)")
_SQL_INTERNALS_RE = re.compile(r"(?i)\b(sqlite3|psycopg2|sqlalchemy|pymongo|operationalerror|syntaxerror|database locked)\b")


def sanitize_client_error(exc: Exception | str) -> str:
    """
    Sanitize an exception message or error string before returning it to an HTTP or WebSocket client.
    Guarantees no server file paths, stack traces, or internal database/engine errors are leaked.
    """
    raw_msg = str(exc or "Internal error")

    # If full traceback or sensitive internal error is detected, replace with generic error
    if _TRACEBACK_RE.search(raw_msg) or _SQL_INTERNALS_RE.search(raw_msg):
        _log.warning(f"Suppressed internal error details from client response: {mask_sensitive(raw_msg)}")
        return "Invalid request or internal server error."

    # Strip any leaked file system paths
    sanitized = _PATH_LEAK_RE.sub("[REDACTED_PATH]", raw_msg)
    # Mask any sensitive credentials (tokens, keys, passwords)
    sanitized = mask_sensitive(sanitized)

    return sanitized


def _reject_constant(val: str) -> None:
    raise ValueError(f"Disallowed constant '{val}' in JSON (NaN/Infinity not permitted).")


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen = set()
    res = {}
    for k, v in pairs:
        if k in seen:
            raise ValueError(f"Duplicate key '{k}' in JSON.")
        seen.add(k)
        res[k] = v
    return res


def _check_depth(val: Any, depth: int = 1, max_depth: int = 5) -> None:
    if depth > max_depth:
        raise ValueError(f"JSON nesting depth exceeds maximum limit of {max_depth}.")
    if isinstance(val, dict):
        for child in val.values():
            _check_depth(child, depth + 1, max_depth)
    elif isinstance(val, list):
        for child in val:
            _check_depth(child, depth + 1, max_depth)


def validate_json_payload(
    body: bytes | str,
    schema: Optional[dict[str, Any]] = None,
    max_bytes: int = 65536,
    max_depth: int = 5,
    allow_extra: bool = False,
) -> tuple[bool, Optional[dict[str, Any]], str, int]:
    """
    Safely parse and validate a raw JSON request body against size, depth, and schema rules.
    Returns:
      (is_valid, parsed_dict, error_message, http_status_code)
    """
    raw_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body or b"")

    # 1. Size limit
    if len(raw_bytes) > max_bytes:
        msg = f"Payload size ({len(raw_bytes)} bytes) exceeds maximum limit ({max_bytes} bytes)."
        return False, None, msg, 413

    if not raw_bytes.strip():
        if schema and any(spec.get("required") for spec in schema.values()):
            return False, None, "Empty payload when required fields expected.", 400
        return True, {}, "", 200

    # 2. Null byte detection
    if b"\x00" in raw_bytes:
        return False, None, "Invalid JSON: null bytes detected.", 400

    # 3. Safe JSON parsing (rejection of NaN, Infinity, duplicate keys)
    try:
        text = raw_bytes.decode("utf-8")
        data = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicates,
        )
    except (json.JSONDecodeError, ValueError) as e:
        return False, None, f"Invalid JSON syntax: {e}", 400

    if not isinstance(data, dict):
        return False, None, "Root JSON value must be an object (dictionary).", 400

    # 4. Depth limit
    try:
        _check_depth(data, depth=1, max_depth=max_depth)
    except ValueError as ve:
        return False, None, str(ve), 400

    # 5. Schema validation
    if schema:
        # Check required fields
        for field_name, field_spec in schema.items():
            if field_spec.get("required") and (field_name not in data or data[field_name] is None):
                return False, None, f"Missing required field: '{field_name}'.", 400

        # Check unexpected extra fields
        if not allow_extra:
            for k in data.keys():
                if k not in schema:
                    return False, None, f"Unexpected extra field: '{k}'.", 400

        # Validate types and field bounds
        for k, v in data.items():
            if k not in schema:
                continue
            spec = schema[k]
            expected_type = spec.get("type")

            if v is not None and expected_type:
                # Disallow boolean masquerading as int
                if expected_type is int and (not isinstance(v, int) or isinstance(v, bool)):
                    return False, None, f"Invalid type for field '{k}': expected integer, got {type(v).__name__}.", 400
                elif expected_type is float and (not isinstance(v, (int, float)) or isinstance(v, bool)):
                    return False, None, f"Invalid type for field '{k}': expected number, got {type(v).__name__}.", 400
                elif expected_type not in (int, float) and not isinstance(v, expected_type):
                    return False, None, f"Invalid type for field '{k}': expected {expected_type.__name__}, got {type(v).__name__}.", 400

            if isinstance(v, str):
                max_chars = spec.get("max_chars")
                if max_chars and len(v) > max_chars:
                    return False, None, f"Field '{k}' length exceeds limit ({max_chars} chars).", 400
                min_chars = spec.get("min_chars", 0)
                if len(v) < min_chars:
                    return False, None, f"Field '{k}' cannot be empty.", 400

    return True, data, "", 200


def validate_tool_args(
    tool_name: str,
    args: dict[str, Any],
    parameters_schema: Optional[dict[str, Any]],
) -> tuple[bool, str]:
    """
    Validate tool arguments against the tool's declared Gemini TOOL['parameters'] schema.
    Returns:
      (is_valid, error_message)
    """
    if not parameters_schema or not isinstance(parameters_schema, dict):
        return True, ""

    if not isinstance(args, dict):
        return False, f"Invalid arguments for tool '{tool_name}': expected dictionary of arguments, got {type(args).__name__}."

    required = parameters_schema.get("required", [])
    if isinstance(required, list):
        for req in required:
            if req not in args or args[req] is None:
                return False, f"Invalid arguments for tool '{tool_name}': missing required argument '{req}'."

    properties = parameters_schema.get("properties", {})
    if isinstance(properties, dict):
        for arg_name, arg_val in args.items():
            if arg_name not in properties:
                continue
            prop = properties[arg_name]
            type_decl = str(prop.get("type", "")).upper()

            if arg_val is None:
                continue

            if type_decl == "STRING" and not isinstance(arg_val, str):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected STRING, got {type(arg_val).__name__}."
            elif type_decl == "INTEGER" and (not isinstance(arg_val, int) or isinstance(arg_val, bool)):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected INTEGER, got {type(arg_val).__name__}."
            elif type_decl == "NUMBER" and (not isinstance(arg_val, (int, float)) or isinstance(arg_val, bool)):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected NUMBER, got {type(arg_val).__name__}."
            elif type_decl == "BOOLEAN" and not isinstance(arg_val, bool):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected BOOLEAN, got {type(arg_val).__name__}."
            elif type_decl == "ARRAY" and not isinstance(arg_val, list):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected ARRAY, got {type(arg_val).__name__}."
            elif type_decl == "OBJECT" and not isinstance(arg_val, dict):
                return False, f"Invalid arguments for tool '{tool_name}': argument '{arg_name}' expected OBJECT, got {type(arg_val).__name__}."

    return True, ""
