# Guia de Instalação Mobile (Termux + PWA) — MARK LV JARVIS

Guia rápido e direto para rodar o JARVIS no celular Android via Termux com controle total através do Dashboard PWA.

---

### a) Instalar Termux e Tailscale no celular e no PC
1. **Termux (Celular)**: Instale exclusivamente via **F-Droid** (a versão da Google Play Store está descontinuada e sem repositórios ativos).
2. **Tailscale (Celular e PC)**: Instale o aplicativo Tailscale em ambos os dispositivos e conecte-os à mesma conta/tailnet. Isso garante conexão direta segura com HTTPS sem precisar abrir portas em roteadores.

---

### b) Instalar dependências no Termux
No terminal do Termux, execute os pacotes do sistema seguidos das dependências Python:

```bash
pkg update && pkg upgrade -y
pkg install -y python git python-numpy python-cryptography
```

Em seguida, dentro do diretório do projeto MARK LV:

```bash
pip install -r requirements-mobile.txt
```

> **Dica**: Você também pode executar diretamente o script automatizado:
> ```bash
> bash scripts/setup_termux.sh
> ```

---

### c) Configurar chave de API no celular (Segurança Crítica)
Crie o arquivo `config/api_keys.json` **diretamente no celular** com uma chave da API Gemini nova.

```bash
mkdir -p config
cat << 'EOF' > config/api_keys.json
{
  "gemini_api_key": "SUA_NOVA_CHAVE_GEMINI_AQUI"
}
EOF
```

> ⚠️ **ATENÇÃO DE SEGURANÇA**:
> - **NUNCA** envie sua chave ou o arquivo `api_keys.json` por chat (WhatsApp, Telegram, Discord), e-mail, Git ou arquivo zip.
> - Crie ou cole a chave exclusivamente direto no terminal do seu dispositivo.

---

### d) Iniciar o JARVIS em modo Headless
Inicie o servidor headless (sem interface gráfica ou dependências de desktop):

```bash
python headless.py
```

Ou execute pelo gerenciador com reinício automático:

```bash
bash scripts/start_mobile.sh
```

O dashboard HTTP estará escutando localmente na porta padrão (8000).

---

### e) Configurar HTTPS com Tailscale, PWA e Microfone
O navegador (Chrome/Android) exige contexto seguro (**HTTPS**) para autorizar o acesso ao microfone (`getUserMedia`).

1. No terminal do Termux (ou da máquina que roda o JARVIS), exponha o dashboard via Tailscale com HTTPS:
   ```bash
   tailscale serve --bg 8000
   ```
   *(Ou `tailscale serve https / http://127.0.0.1:8000` conforme a versão do Tailscale CLI)*.
2. Abra a URL HTTPS gerada (ex.: `https://seu-dispositivo.ts.net`) no Google Chrome do celular.
3. Faça login com o PIN cadastrado.
4. No menu do Chrome (três pontos), selecione **"Adicionar à tela inicial"** ou **"Instalar aplicativo"** para instalar o PWA.
5. Quando solicitado, conceda permissão de **Microfone** para habilitar o comando por voz bidirecional.

---

### f) Manter o Termux em execução em segundo plano
Para evitar que o Android encerre o processo do Termux ao desligar a tela ou alternar entre aplicativos:

1. **Wake Lock no Termux**: Execute no terminal:
   ```bash
   termux-wake-lock
   ```
   *(O script `scripts/start_mobile.sh` ativa isso automaticamente ao iniciar)*.
2. **Otimização de Bateria do Android**:
   - Acesse **Configurações do Android** > **Aplicativos** > **Termux**.
   - Em **Bateria**, selecione **Sem restrições** (ou desative a Otimização de Bateria para o Termux).
   - Se o seu aparelho possuir gerenciadores agressivos de segundo plano (Xiaomi MIUI/HyperOS, Samsung OneUI), fixe o Termux na lista de apps recentes.
