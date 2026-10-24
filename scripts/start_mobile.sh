#!/usr/bin/env bash
# ==============================================================================
# scripts/start_mobile.sh — Gerenciador de execução mobile com auto-restart
#
# Ativa termux-wake-lock para manter o serviço ativo em segundo plano,
# executa headless.py com redirecionamento de logs (com mascaramento de chaves)
# e reinício automático em caso de encerramento inesperado.
# ==============================================================================

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

LOG_DIR="${PROJECT_ROOT}/logs"
LOG_FILE="${LOG_DIR}/mobile.log"

mkdir -p "${LOG_DIR}"

# 1. Ativar Termux Wake Lock
WAKE_LOCK_ACTIVE=0
if command -v termux-wake-lock >/dev/null 2>&1; then
    echo "[start_mobile] Ativando termux-wake-lock..."
    termux-wake-lock
    WAKE_LOCK_ACTIVE=1
fi

cleanup() {
    echo ""
    echo "[start_mobile] Encerrando serviço mobile..."
    if [ "${WAKE_LOCK_ACTIVE}" -eq 1 ] && command -v termux-wake-unlock >/dev/null 2>&1; then
        echo "[start_mobile] Liberando termux-wake-unlock..."
        termux-wake-unlock || true
    fi
    exit 0
}

trap cleanup SIGINT SIGTERM

echo "============================================================"
echo "  MARK LV JARVIS — Modo Mobile Headless"
echo "  Log: ${LOG_FILE}"
echo "  Pressione Ctrl+C para encerrar."
echo "============================================================"

cd "${PROJECT_ROOT}"

# Determinar comando python
PYTHON_CMD="python3"
if ! command -v python3 >/dev/null 2>&1 && command -v python >/dev/null 2>&1; then
    PYTHON_CMD="python"
fi

# Filtro para mascarar possíveis chaves nos logs em tempo real
mask_secrets() {
    sed -E -e 's/AIza[0-9A-Za-z\-_]{35}/AIza[REDACTED]/g' \
           -e 's/Bearer [A-Za-z0-9\-._~+/]{20,}/Bearer [REDACTED]/g'
}

while true; do
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Iniciando JARVIS Headless..." | tee -a "${LOG_FILE}"

    # Executa com saída duplicada no terminal e no arquivo de log seguro
    "${PYTHON_CMD}" headless.py 2>&1 | mask_secrets | tee -a "${LOG_FILE}"
    EXIT_CODE="${PIPESTATUS[0]}"

    if [ "${EXIT_CODE}" -eq 0 ]; then
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] Processo encerrado normalmente (código 0)." | tee -a "${LOG_FILE}"
        break
    else
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] [ALERTA] JARVIS encerrou inesperadamente (código ${EXIT_CODE}). Reiniciando em 3s..." | tee -a "${LOG_FILE}"
        sleep 3
    fi
done

if [ "${WAKE_LOCK_ACTIVE}" -eq 1 ] && command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock || true
fi
