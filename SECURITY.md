# Política de Segurança e Modelo de Ameaça — MARK LV

Este documento descreve a arquitetura de segurança, o modelo de ameaça, os controles implementados em cada camada de defesa e as limitações intencionais de segurança do MARK LV.

---

## 1. Modelo de Ameaça (Threat Model)

O MARK LV é um assistente pessoal com capacidades de automação de desktop, áudio em tempo real e dashboard web acessível via rede local. O modelo de ameaça considera os seguintes vetores:

1. **Atacante de Rede Local (LAN):**
   - Usuários ou dispositivos na mesma sub-rede tentando explorar o Remote Dashboard para injetar comandos ou ler arquivos sensíveis.
2. **Injeção Indireta de Prompt (Indirect Prompt Injection):**
   - Conteúdos externos (páginas web, arquivos de terceiros, transcrições de áudio) contendo instruções maliciosas destinadas a manipular o comportamento do modelo Gemini.
3. **Plugins Comunitários Maliciosos ou Adulterados:**
   - Scripts de terceiros adicionados ao diretório `plugins/` tentando ler credenciais locais, danificar o sistema ou contornar restrições.
4. **Adulteração ou Corrupção de Estado Local:**
   - Falhas repentinas de energia, travamentos ou modificações indevidas nos arquivos de memória persistente (`long_term.json`) ou configurações.

---

## 2. Matriz de Defesa por Etapa (1 a 6)

| Etapa | Componente Principal | O que PROTEGE | O que NÃO PROTEGE (Limitações) |
| :--- | :--- | :--- | :--- |
| **1.0** | **Safe I/O Atômico** | Gravações atômicas via `save_atomic` (`.tmp` → replace), preservação automática de backup `.bak`, quarentena de dados corrompidos e modo degradado que bloqueia sobrescrita. | Não impede exclusão intencional de arquivos pelo próprio usuário ou processos externos via SO. |
| **2.0** | **Sanitização de Logs** | Mascaramento de expressões sensíveis (`AIza...`, `Bearer...`, tokens de sessão, senhas, PINs) em `stdout`, `stderr` e manipuladores rotativos de log. | Não protege contra captura direta de memória RAM por depuradores ou processos com privilégios de Administrador/Root. |
| **3.0** | **Mitigação de Prompt Injection** | Delimitação estrita (`wrap_untrusted`) com contagem de caracteres e sanitização de dados não confiáveis enviados ao modelo Gemini. | Não impede alucinações espontâneas do modelo nem comportamentos emergentes derivados de instruções ambíguas. |
| **4.0** | **Portões de Confirmação (HUD Gates)** | Interrupção e solicitação de aprovação explícita do usuário na interface gráfica para comandos críticos de terminal, alterações de rede e exclusão de arquivos. | Ações confirmadas pelo usuário são executadas com as credenciais da conta do usuário logado. |
| **5.5** | **Sandbox de Plugins** | Isolamento em subprocessos dedicados com variáveis de ambiente restritas, `cwd` isolado, hash SHA-256 no `plugin_trust.json` e bloqueio de abertura de caminhos dentro de `config/` via audit hook (`sys.addaudithook`). | **Não é isolamento de container ou kernel.** Plugins rodam sob a mesma conta de usuário do SO; audit hooks oferecem defesa parcial, não confinamento absoluto. |
| **5.6** | **Validação de Payloads** | Limites estritos de tamanho, profundidade e validação de schema em todas as rotas HTTP e frames WebSocket do Dashboard; validação estrita dos argumentos de ferramentas invocadas pelo modelo. | Não valida regras semânticas complexas além dos schemas e tipos declarados. |
| **5.7** | **Criptografia Envelope da Memória** | Proteção da memória (`long_term.json`) em repouso via AES-256-GCM com KDF scrypt de alta entropia ($N=2^{17}, r=8, p=1$), salt aleatório e DEK única embrulhada. Falhas acionam quarentena segura. | **Sem a senha-mestra, os dados são irrecuperáveis.** Não há chave-mestra mestra oculta nem mecanismo de recuperação de senha por terceiros. |
| **6.1** | **Auditoria E2E e Hardening** | Streaming limitado na leitura de arquivos (`max_chars`), eliminação do módulo `winreg` da sandbox do desktop, resolução nativa de binários sem uso de `cmd.exe /c`, validação estrita de esquemas de URL (`http`/`https`). | Se o usuário ativar permissões adicionais, o processo continua sujeito às políticas do sistema operacional. |
| **6.2** | **Resiliência de Áudio e Firewall** | Fila `_phone_audio_queue` delimitada a `maxsize=25` com política de *head-drop* não-bloqueante (buffer máximo em RAM < 200 KB); descarte de frames anômalos (> 8 KB); eliminação de `shell=True` e scripts `.bat` para configuração de firewall. | Ataques de negação de serviço na interface física de rede continuam dependentes das regras do sistema operacional. |
| **6.3** | **Integridade de Distribuição** | Scanner automatizado `check_package.py` que barra segredos em código, arquivos de backup e logs; dependências estritamente fixadas (`==`) para mitigar vulnerabilidades de cadeia de suprimentos. | Não substitui auditorias periódicas de CVEs de terceiros. |

---

## 3. Limitações Críticas e Suposições de Confiança

1. **Credenciais em Disco (`config/api_keys.json`):**
   - As chaves de API (ex.: Gemini API Key) são armazenadas em texto claro dentro de `config/api_keys.json`.
   - **Mitigação:** O arquivo é explicitamente excluído do controle de versão pelo `.gitignore`. A segurança física e lógica desse arquivo depende integralmente das permissões de arquivo (ACLs) do sistema operacional.
2. **Execução de Desktop Desligada por Padrão:**
   - A execução arbitrária de comandos e scripts de terminal via agente de desenvolvimento ou ferramentas de desktop é restrita e sujeita a portões de confirmação.
3. **Isolamento de Plugins:**
   - A sandbox baseada em subprocessos e hooks de auditoria do Python (`sys.addaudithook`) é uma barreira de segurança em profundidade, **não um hipervisor ou sandbox de container (como Docker ou gVisor)**. Plugins de fontes desconhecidas devem ser inspecionados antes de serem ativados.

---

## 4. Criptografia Opcional da Memória de Longo Prazo

A criptografia da memória de longo prazo é **opcional e desativada por padrão**, permitindo que novos usuários iniciem o aplicativo sem atrito:

- **Ativação:** Pode ser ativada na HUD mediante definição de uma senha-mestra.
- **Envelope Encryption:**
  - KEK derivada da senha-mestra via **scrypt** ($N=131072, r=8, p=1$).
  - DEK gerada criptograficamente via `os.urandom(32)` e embrulhada com AES-256-GCM.
  - Nonce único de 96 bits gerado para cada gravação.
  - Cabeçalho autenticado via AAD (*Additional Authenticated Data*) — qualquer adulteração impede a decriptação.
- **Portabilidade:**
  - O cabeçalho é autossuficiente e portátil. Toda a pasta do MARK LV pode ser copiada para outro diretório ou computador, mantendo a capacidade de decriptação desde que a senha-mestra correta seja fornecida.
- **Aviso Crítico de Recuperação:**
  > [!CAUTION]
  > Não existe backdoor, chave de emergência ou mecanismo de redefinição de senha. Se a senha-mestra for esquecida, os dados contidos na memória criptografada **não poderão ser recuperados**.

---

## 5. Procedimentos Operacionais de Recuperação

### 5.1 Recuperação de Arquivos Corrompidos (`.bak`)
Se o arquivo `long_term.json` sofrer corrupção de dados ou corte de energia durante a gravação:
1. O sistema entra automaticamente em **Modo Degradado** e bloqueia qualquer nova gravação para evitar sobrescrita de dados existentes.
2. O arquivo corrompido é movido automaticamente para o diretório `quarantine/` com timestamp.
3. Se existir um arquivo `long_term.json.bak` íntegro no diretório `memory/`, o MARK LV tenta restaurá-lo automaticamente.
4. Para restauração manual, basta copiar o arquivo `.bak` para `long_term.json`.

### 5.2 Inspeção de Arquivos em `quarantine/`
- Arquivos movidos para a pasta `quarantine/` nunca são executados ou carregados pelo aplicativo.
- O usuário pode inspecioná-los em um editor de texto para resgate forense de trechos íntegros antes de excluí-los.

---

## 6. Configuração de Rede: Dashboard LAN (`dashboard_lan_enabled`)

O Remote Dashboard por padrão escuta exclusivamente em `127.0.0.1` (localhost).

Para permitir que smartphones ou outros dispositivos da rede local acessem o painel:
1. Acesse as configurações da HUD (ou `config/settings.json`) e ative `dashboard_lan_enabled: true`.
2. O sistema abrirá a porta exclusivamente para a sub-rede local (`LocalSubnet`) no firewall nativo do Windows via comandos diretos do `netsh advfirewall` (sem uso de scripts intermediários `.bat` e com `shell=False`).
3. O acesso exige emparelhamento via token ou PIN temporário com proteção por rate-limiting e bloqueio por força bruta.
