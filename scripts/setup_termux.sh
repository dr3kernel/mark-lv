#!/usr/bin/env bash
# ==============================================================================
# scripts/setup_termux.sh — Preparação automatizada do ambiente Termux (Android)
#
# Instala dependências nativas e Python para o modo headless do MARK LV JARVIS.
# NÃO grava nem solicita chaves de API por motivos de segurança.
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "============================================================"
echo "  MARK LV JARVIS — Instalação no Termux (Android)"
echo "============================================================"

# 1. Verificar gerenciador de pacotes do Termux
if command -v pkg >/dev/null 2>&1; then
    echo "[1/4] Atualizando repositórios do Termux..."
    pkg update -y
    echo "[2/4] Instalando pacotes de sistema necessários (Python, Git, NumPy, Cryptography)..."
    pkg install -y python git python-numpy python-cryptography
else
    echo "[AVISO] Comando 'pkg' não encontrado. Certifique-se de estar no Termux ou que Python/Git estejam instalados."
fi

# 2. Verificar versões dos componentes principais
echo "[3/4] Verificando versões instaladas..."
if command -v python3 >/dev/null 2>&1; then
    echo "  - Python:        $(python3 --version)"
else
    echo "  - [ERRO] python3 não encontrado!"
    exit 1
fi

if command -v git >/dev/null 2>&1; then
    echo "  - Git:           $(git --version)"
fi

python3 -c "import numpy; print('  - NumPy:        ', numpy.__version__)" 2>/dev/null || echo "  - [AVISO] NumPy nativo não detectado via python3."
python3 -c "import cryptography; print('  - Cryptography: ', cryptography.__version__)" 2>/dev/null || echo "  - [AVISO] Cryptography nativo não detectado via python3."

# 3. Instalar requirements-mobile.txt
echo "[4/4] Instalando dependências Python (requirements-mobile.txt)..."
cd "${PROJECT_ROOT}"

if [ -f "requirements-mobile.txt" ]; then
    pip install --no-cache-dir -r requirements-mobile.txt
else
    echo "  - [ERRO] requirements-mobile.txt não encontrado na raiz do projeto!"
    exit 1
fi

# 4. Orientação sobre chaves de API (Segurança)
echo ""
echo "============================================================"
echo "  Ambiente preparado com sucesso!"
echo "============================================================"
if [ ! -f "config/api_keys.json" ]; then
    echo "[AVISO] 'config/api_keys.json' não encontrado."
    echo "Crie o arquivo localmente no celular com a sua chave Gemini:"
    echo ""
    echo "  mkdir -p config"
    echo "  cat << 'EOF' > config/api_keys.json"
    echo "  {"
    echo '    "gemini_api_key": "SUA_NOVA_CHAVE_GEMINI_AQUI"'
    echo "  }"
    echo "  EOF"
    echo ""
fi

echo "Para iniciar o JARVIS:"
echo "  bash scripts/start_mobile.sh"
echo "  (ou: python headless.py)"
echo "============================================================"
