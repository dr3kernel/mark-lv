"""
core/plugin_runner.py — Subprocess runner and execution sandbox for JARVIS plugins.

Guarantees:
- Execution happens in a detached child process (sys.executable, shell=False).
- Sanitized minimal environment: NO API keys, tokens, or app secrets leaked into child env.
- Restricted cwd to allowlisted plugins/ directory.
- Strict path confinement: files outside plugins/ are rejected before invocation.
- Strict timeout enforcement with kill() on runaway plugins.
- Bounded stdout/stderr with automatic secret redaction via mask_sensitive.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from core.logger import get_logger, mask_sensitive

_log = get_logger("plugin_runner")

# Environment keys permitted to pass into the sandbox for Python runtime functionality
_ALLOWED_ENV_VARS = {
    "SYSTEMROOT",
    "PATH",
    "TEMP",
    "TMP",
    "PATHEXT",
    "COMSPEC",
    "WINDIR",
    "SYSTEMDRIVE",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "PYTHONPATH",
    "PYTHONHOME",
    "LANG",
    "LC_ALL",
}

_SENSITIVE_KEY_SUBSTRINGS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASS",
    "SENHA",
    "CREDENTIAL",
    "AUTH",
    "GEMINI",
    "ELEVEN",
    "DEK",
    "PIN",
)


def _build_sanitized_env() -> dict[str, str]:
    """Build a minimal environment dictionary free of any host secrets."""
    clean_env = {}
    for k, v in os.environ.items():
        k_upper = k.upper()
        if k_upper in _ALLOWED_ENV_VARS:
            # Exclude even if in allowed list if name contains sensitive keywords
            if not any(sub in k_upper for sub in _SENSITIVE_KEY_SUBSTRINGS):
                clean_env[k] = v

    # Ensure UTF-8 execution for child
    clean_env["PYTHONIOENCODING"] = "utf-8"
    clean_env["PYTHONUTF8"] = "1"
    clean_env["PYTHONDONTWRITEBYTECODE"] = "1"
    return clean_env


def _validate_path_confinement(plugin_path: Path, plugins_dir: Path) -> Path:
    """Ensure plugin_path is strictly within plugins_dir."""
    resolved_path = plugin_path.resolve()
    resolved_dir = plugins_dir.resolve()
    try:
        resolved_path.relative_to(resolved_dir)
    except ValueError:
        raise PermissionError(
            f"Plugin path '{resolved_path}' is outside allowlisted plugins directory '{resolved_dir}'."
        )
    return resolved_path


def run_plugin_isolated(
    plugin_path: Path | str,
    parameters: dict[str, Any],
    plugins_dir: Path | str,
    timeout: float = 15.0,
    max_output_bytes: int = 65536,
    player: Any = None,
    logger: Optional[Callable[[str], None]] = None,
) -> dict[str, Any]:
    """
    Execute a plugin inside a dedicated subprocess with clean environment and limits.
    Returns:
      {"status": "ok", "result": str} or {"status": "error", "error": str}
    """
    p_path = Path(plugin_path)
    p_dir = Path(plugins_dir)

    try:
        resolved_path = _validate_path_confinement(p_path, p_dir)
    except PermissionError as pe:
        _log.error(str(pe))
        return {"status": "error", "error": str(pe)}

    if not resolved_path.exists() or not resolved_path.is_file():
        return {"status": "error", "error": f"Plugin file not found: {resolved_path}"}

    clean_env = _build_sanitized_env()
    project_root = Path(__file__).resolve().parent.parent
    clean_env["PYTHONPATH"] = str(project_root)

    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--plugin-file",
        str(resolved_path),
        "--plugins-dir",
        str(p_dir.resolve()),
        "--config-dir",
        str((p_dir.parent / "config").resolve()),
    ]

    input_payload = json.dumps({"parameters": parameters}).encode("utf-8")

    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(p_dir.resolve()),
            env=clean_env,
        )

        stdout_bytes, stderr_bytes = proc.communicate(input=input_payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        if proc:
            proc.kill()
            try:
                proc.communicate(timeout=2.0)
            except Exception:
                pass
        err_msg = f"Plugin '{p_path.stem}' timed out after {timeout}s."
        _log.warning(err_msg)
        return {"status": "error", "error": err_msg}
    except Exception as e:
        if proc:
            proc.kill()
        err_msg = f"Failed to execute plugin subprocess: {e}"
        _log.error(err_msg, exc_info=True)
        return {"status": "error", "error": err_msg}

    # Decode and cap outputs
    stdout_raw = stdout_bytes[:max_output_bytes].decode("utf-8", errors="replace")
    stderr_raw = stderr_bytes[:max_output_bytes].decode("utf-8", errors="replace")

    # Mask sensitive credentials in logs / outputs
    masked_stderr = mask_sensitive(stderr_raw.strip())
    if masked_stderr and logger:
        logger(masked_stderr)

    # Separate child runner protocol line from arbitrary plugin prints
    plugin_result = None
    stdout_lines = stdout_raw.splitlines()
    for line in reversed(stdout_lines):
        line_clean = line.strip()
        if line_clean.startswith("__PLUGIN_RUNNER_OUTPUT__:"):
            payload_str = line_clean.split(":", 1)[1].strip()
            try:
                plugin_result = json.loads(payload_str)
                break
            except Exception:
                pass

    # Log any prints emitted by the plugin with secret masking
    for line in stdout_lines:
        line_clean = line.strip()
        if line_clean.startswith("__PLUGIN_RUNNER_OUTPUT__:"):
            continue
        masked_line = mask_sensitive(line)
        if logger:
            logger(masked_line)
        if player and hasattr(player, "write_log"):
            try:
                player.write_log(masked_line)
            except Exception:
                pass

    if plugin_result is None:
        err = f"Plugin process exited without protocol response (code {proc.returncode}): {masked_stderr}"
        return {"status": "error", "error": err}

    return plugin_result


def _install_audit_hook(config_dir: Path) -> None:
    """
    Partial in-process mitigation using Python's sys.addaudithook.
    Blocks attempts by sandboxed plugin code to open files inside the config directory.
    NOTE: This is partial defense-in-depth, NOT full OS-level sandbox isolation.
    """
    resolved_config = config_dir.resolve()

    def _audit_hook(event: str, args: tuple) -> None:
        if event == "open":
            target = args[0]
            if isinstance(target, (str, bytes, os.PathLike)):
                try:
                    p = Path(os.fsdecode(target)).resolve()
                    if p == resolved_config or resolved_config in p.parents:
                        raise PermissionError(
                            f"Access to '{p}' inside config directory is blocked by audit hook."
                        )
                except Exception as e:
                    if isinstance(e, PermissionError):
                        raise
                    pass

    sys.addaudithook(_audit_hook)


# ── Subprocess Entrypoint ─────────────────────────────────────────────────────

def _child_entrypoint():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin-file", required=True)
    parser.add_argument("--plugins-dir", required=True)
    parser.add_argument("--config-dir", required=False, default=None)
    args = parser.parse_args()

    plugin_path = Path(args.plugin_file)
    plugins_dir = Path(args.plugins_dir)
    config_dir = Path(args.config_dir) if args.config_dir else (plugins_dir.parent / "config")

    _install_audit_hook(config_dir)

    try:
        _validate_path_confinement(plugin_path, plugins_dir)
    except Exception as pe:
        out = {"status": "error", "error": f"Security violation: {pe}"}
        print(f"__PLUGIN_RUNNER_OUTPUT__:{json.dumps(out)}")
        sys.exit(1)

    # Read parameters from stdin
    try:
        raw_in = sys.stdin.read()
        payload = json.loads(raw_in) if raw_in.strip() else {}
        parameters = payload.get("parameters", {})
    except Exception as e:
        out = {"status": "error", "error": f"Invalid input payload: {e}"}
        print(f"__PLUGIN_RUNNER_OUTPUT__:{json.dumps(out)}")
        sys.exit(1)

    # Load module dynamically
    try:
        module_name = f"sandboxed_plugin_{plugin_path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, plugin_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Could not build spec for {plugin_path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        run_fn = getattr(module, "run", None)
        if not callable(run_fn):
            raise AttributeError("Plugin module does not declare a callable run(parameters) function.")

        sig = inspect.signature(run_fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        kwargs = {}
        if has_var_kw or "player" in sig.parameters:
            kwargs["player"] = None
        if has_var_kw or "session_memory" in sig.parameters:
            kwargs["session_memory"] = None

        result_val = run_fn(parameters, **kwargs)
        result_str = str(result_val) if result_val is not None else "Done."
        out = {"status": "ok", "result": result_str}
    except Exception as e:
        out = {"status": "error", "error": str(e)}

    print(f"__PLUGIN_RUNNER_OUTPUT__:{json.dumps(out)}")
    sys.exit(0 if out["status"] == "ok" else 1)


if __name__ == "__main__":
    _child_entrypoint()
