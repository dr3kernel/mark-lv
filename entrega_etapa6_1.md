# RELATÓRIO DE AUDITORIA E2E — ETAPA 6.1 (READ-ONLY)

**Data:** 17/10/2026  
**Branch:** `mark-lv/etapa-6-1` (a partir de `mark-lv/etapa-5-7`)  
**Status do Repositório:** READ-ONLY (Nenhum código de produção alterado)

---

## ⚠️ ALERTA DE SEGURANÇA (CONDIÇÃO DE PARADA)

> [!WARNING]
> **Segredo em texto claro localizado em arquivo local no disco:**
> **Caminho:** `config/api_keys.json`  
> **Conteúdo sensível:** Chave ativa de API do provedor Gemini / LLM.  
> Conforme a regra de conformidade, **o valor do segredo NÃO foi exibido nem registrado neste relatório**.  
> **Status no Git:** O arquivo `config/api_keys.json` está devidamente listado no `.gitignore` e **NÃO** foi commitado no histórico do Git (`git log --all -p` verificado: 0 segredos reais commitados). Contudo, a persistência em texto claro no sistema de arquivos local representa um achado crítico para o plano de empacotamento.

---

## 1. Resumo Executivo da Auditoria

A auditoria E2E inspecionou integralmente os arquivos de código-fonte (`actions/`, `core/`, `dashboard/`, `memory/`, `plugins/`, `tests/`, `main.py`, `ui.py`), analisando padrões de risco (injeção de comandos, execução de código, deserialização insegura, esgotamento de recursos, vazamento de segredos, validação de caminhos e backpressure).

Todos os testes da suíte de regressão continuam 100% verdes (**136 testes passados** com `--timeout=60` no ambiente `mark-lv-dev-venv`).

---

## 2. Varredura Sistemática do Repositório (Caminho:Linha)

### 2.1 `shell=True` (3 ocorrências em código de produção)
- `actions/computer_settings.py:204`: `subprocess.run(..., shell=True, capture_output=True)` (pipeline xrandr em fallback Linux).
- `actions/computer_settings.py:233`: `subprocess.run(..., shell=True, capture_output=True)` (pipeline xrandr em fallback Linux).
- `dashboard/server.py:176`: `subprocess.run([bat_path], capture_output=True, timeout=8, shell=True)` (execução de `.bat` temporário para configuração de firewall).

### 2.2 `eval()` (0 ocorrências)
- Nenhuma chamada `eval()` encontrada em código executável. As menções existentes limitam-se a comentários e ao AST-checker de `actions/desktop.py`.

### 2.3 `exec()` (1 ocorrência em ferramentas de desktop)
- `actions/desktop.py:197`: `exec(compiled, sandbox)` (motor de execução de código Python desktop). *Observação: protegido por confirmação humana interativa `confirm.request` e flag desativada por padrão `ENABLE_DESKTOP_EXEC=False`.*
- *(Nota: `ui.py:5594` executa `self._app.exec()` que é o event loop do PyQt6).*

### 2.4 `pickle` (0 ocorrências)
- Nenhuma utilização de `pickle` encontrada.

### 2.5 `yaml.load` (0 ocorrências)
- Nenhuma chamada `yaml.load` encontrada (a palavra "yaml" aparece apenas em `actions/file_processor.py:57` como extensão de arquivo permitida).

### 2.6 `os.system` (0 ocorrências como comando)
- Nenhuma execução de comandos via `os.system`. As ocorrências encontradas referem-se estritamente à chave de configuração `"os_system"` no arquivo `config/api_keys.json`.

### 2.7 `open()` e `json.load()` sem limite de tamanho ou proteção de I/O
Diversos módulos de ações abrem arquivos diretamente sem usar o mecanismo protegido `safe_io.load_json_safe`:
- `actions/code_helper.py:28`: `json.load(f)["gemini_api_key"]`
- `actions/computer_control.py:44`: `json.loads(_CONFIG_PATH.read_text(...))`
- `actions/computer_control.py:150`: `json.loads(_MEMORY_PATH.read_text(...))`
- `actions/computer_settings.py:43`: `json.load(f)["gemini_api_key"]`
- `actions/desktop.py:79`: `json.load(f)["gemini_api_key"]`
- `actions/dev_agent.py:36`: `json.load(f)["gemini_api_key"]`
- `actions/file_processor.py:34`: `json.load(f)["gemini_api_key"]`
- `actions/flight_finder.py:23`: `json.load(f)["gemini_api_key"]`
- `actions/web_search.py:78`: `json.load(f)["gemini_api_key"]`
- `actions/youtube_video.py:62`: `json.load(f)["gemini_api_key"]`
- `main.py:301`: `json.load(f)["gemini_api_key"]`
- `main.py:971`: `json.loads(open(API_CONFIG_PATH, ...).read())`
- `ui.py:78`: `json.loads(API_FILE.read_text(...))`

### 2.8 `print()` e `traceback` com potencial vazamento de dados sensíveis
- `actions/desktop.py:202`: `print(f"[Desktop] Exec error: {e}\nCode:\n{code[:300]}")` (emite código e erro diretamente para stdout sem passar pela máscara de logs).
- `core/llm_client.py:324`: `print(f"[LLM] HTTPError: {e.response.status_code} – {e.response.text[:200]}")` (respostas HTTP de provedores externos podem conter tokens ou dados de cabeçalho).
- `main.py:1173`: `print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")` (imprime valores de fatos memorizados diretamente no stdout; se o usuário memorizar senhas, são exibidas em claro no terminal).
- `main.py:2088`: `print(f"[Dashboard] Command error: {e}")` (mensagens de erro do dashboard para stdout).

### 2.9 Caminhos sem validação ou confinamento (Traversal / Arbitrary File Access)
- `actions/code_helper.py:62-63, 75, 83`: `_resolve_save_path()` aceita qualquer caminho absoluto fornecido pelo modelo e grava via `path.write_text()`, permitindo escrita fora do diretório seguro.
- `actions/file_processor.py:789`: `file_processor()` aceita qualquer caminho absoluto do sistema sem confinar a raízes aprovadas (`_SAFE_ROOTS`).
- `actions/browser_control.py:426`: `os.startfile(url)` no Windows repassa `url` ao `ShellExecute` sem verificar se começa com `http://` ou `https://`.

### 2.10 `importlib` dinâmico
- `core/action_loader.py:181`: Carga dinâmica de módulos de ferramentas locais (`spec_from_file_location`).
- `core/plugin_loader.py:290`: Carga dinâmica do manifesto e interface de plugins.
- `core/plugin_runner.py:269`: Carga isolada em subprocesso com diretório allowlisted.
- `core/wake_word.py:38` e `core/installer.py:9`: Verificação de presença de pacotes via `importlib.util.find_spec`.

---

## 3. Análise Detalhada dos Itens Específicos (a–f)

### a) `actions/file_controller.read_file` carrega arquivo inteiro na RAM
- **Localização:** `actions/file_controller.py:407-410`
- **Código:**
  ```python
  content = target.read_text(encoding="utf-8", errors="ignore")
  if len(content) > max_chars:
      content = content[:max_chars] + f"\n\n[Truncated — {len(content)} total chars]"
  return content
  ```
- **Vulnerabilidade:** A leitura via `read_text()` carrega o arquivo **inteiro** na memória antes de aplicar o corte `max_chars`. Se for solicitado ler um arquivo de 5 GB a 20 GB (ex.: banco de dados, log ou vídeo), o processo sofrerá exaustão de memória (OOM crash DoS).
- **Correção Proposta:** Verificar previamente `target.stat().st_size` e ler no máximo `max_chars * 4` bytes via stream (`with open(...) as f: f.read(max_chars)`).

### b) `winreg` exposto em `actions/desktop.py`
- **Localização:** `actions/desktop.py:126-132`
- **Código:**
  ```python
  sandbox["winreg"] = type("winreg", (), {
      # Sadece okuma
      "OpenKey":      winreg.OpenKey,
      "QueryValueEx": winreg.QueryValueEx,
      "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
  })()
  ```
- **Vulnerabilidade:** O objeto `winreg` é injetado no ambiente do `exec()`. Embora o comentário indique leitura, `OpenKey` aceita flags de acesso do Windows (`access=winreg.KEY_SET_VALUE` ou `KEY_ALL_ACCESS`). Além disso, a capacidade de ler recursivamente chaves do registro do usuário expõe dados pessoais, histórico, configurações de proxy e credenciais locais.
- **Correção Proposta:** Remover `winreg` do sandbox do `exec()` ou substituir por funções de leitura especializadas e estritas que só aceitam caminhos de chave previamente autorizados.

### c) Quarentena em `memory_manager.py` decidida pelo texto do erro
- **Localização:** `memory/memory_manager.py:157-162`
- **Código:**
  ```python
  err_str = str(e).lower()
  if "tag mismatch" in err_str or "tamper" in err_str or "truncated" in err_str or "magic" in err_str:
      q_dest = safe_io.quarantine(MEMORY_PATH, reason=str(e))
  ```
- **Vulnerabilidade:** A decisão de mover um arquivo de memória para quarentena depende de substrings no `str(e)`. Se a mensagem de erro do OpenSSL/cryptography for ligeiramente modificada, a quarentena não será acionada. Se um erro de senha contiver acidentalmente essas palavras, um arquivo válido com senha incorreta poderia ser colocado indevidamente em quarentena.
- **Correção Proposta:** Criar hierarquia de exceções tipadas em `core/crypto_store.py`:
  - `class CorruptedDataError(DecryptionError)` (dispara quarentena)
  - `class InvalidPasswordError(DecryptionError)` (não dispara quarentena, apenas entra em modo degradado)
  - Decidir com `isinstance(e, CorruptedDataError)`.

### d) `_open_vscode` com `cmd.exe`: ainda existe algum caminho?
- **Localização:** `actions/dev_agent.py:341-352`
- **Código:**
  ```python
  vscode_candidates = [
      "code",
      rf"C:\Users\{Path.home().name}\AppData\Local\Programs\Microsoft VS Code\bin\code.cmd",
      r"C:\Program Files\Microsoft VS Code\bin\code.cmd",
  ]
  for cmd in vscode_candidates:
      if cmd.lower().endswith(".cmd") or cmd.lower().endswith(".bat"):
          args = ["cmd.exe", "/c", cmd, str(project_dir)]
  ```
- **Diagnóstico:** **SIM, ainda existe caminho via `cmd.exe`.** Embora `_CMD_UNSAFE_CHARS` bloqueie caracteres óbvios, invocar `cmd.exe /c` aciona o parser do interpretador de comandos do Windows, vulnerável a peculiaridades de escape de variáveis de ambiente (`%VAR%`) e manipulação de aspas.
- **Correção Proposta:** Localizar diretamente o executável PE `Code.exe` (ex.: `...\Microsoft VS Code\Code.exe`), chamando o binário nativo com `shell=False` sem intermediar com `cmd.exe /c code.cmd`.

### e) Segredos em texto claro e cobertura do `.gitignore`
- **Diagnóstico:**
  1. `config/api_keys.json` contém segredo em texto claro no disco (protegido pelo `.gitignore`, mas desprotegido no sistema de arquivos local).
  2. `quarantine/` **NÃO** está no `.gitignore`. Se um arquivo contendo memórias corrompidas for colocado em quarentena, ele fica exposto a commits acidentais.
  3. `config/plugin_trust.json` e `plugin_trust.json` **NÃO** estão no `.gitignore`.
  4. Backups de memória em `memory/*.bak*`, `memory/*.pre_encrypt.bak` e envelopes exportados `*.enc` **NÃO** estão explicitamente cobertos no `.gitignore` (apenas `memory/long_term.json` e `memory/*.db` constam no `.gitignore`).
- **Correção Proposta:** Adicionar ao `.gitignore`:
  ```gitignore
  quarantine/
  config/plugin_trust.json
  plugin_trust.json
  memory/*.bak*
  memory/*.pre_encrypt.bak
  memory/*.enc
  ```

### f) Tamanho de fila e backpressure em `_phone_audio_queue`
- **Localização:** `dashboard/server.py:457, 829` e `main.py:2037-2053`
- **Diagnóstico:**
  - `self._phone_audio_queue = asyncio.Queue(maxsize=200)`: 200 chunks a 32 KB permite um buffer máximo de até 6.4 MB na memória.
  - Para áudio PCM em tempo real (chunks típicos de 40ms a 1280 bytes), 200 itens representam **8 segundos de latência acumulada**.
  - A política atual descarta novos frames via `put_nowait` silencioso sob `QueueFull` (*tail drop*). Isso faz com que o assistente responda com 8 segundos de atraso e descarte a fala presente.
  - Não há sinalização de backpressure enviada via WebSocket para o telefone desacelerar a captura.
- **Correção Proposta:**
  - Reduzir `maxsize` para 25 (~1 segundo de áudio).
  - Implementar *head drop* (ao encher a fila, descarta o frame mais antigo via `get_nowait()` e enfileira o mais recente), preservando a fala atual.
  - Reduzir o limite de frame do WebSocket de 32 KB para 4 KB.

---

## 4. Matriz de Achados Priorizados

| ID | Severidade | Módulo / Linha | Descrição do Risco | Correção Proposta |
|:---|:---|:---|:---|:---|
| **SEC-01** | **CRÍTICO** | `config/api_keys.json` | Chave de API gravada em texto claro no disco local. | Implementar envelope encryption local (DPAPI no Windows / Keychain no macOS / KEK com senha). |
| **SEC-02** | **CRÍTICO** | `.gitignore` | `quarantine/`, `plugin_trust.json` e `memory/*.bak*` ausentes no `.gitignore`. | Adicionar regras estritas no `.gitignore` impedindo versionamento de quarentenas e backups. |
| **SEC-03** | **CRÍTICO** | `actions/file_controller.py:407` | `read_file` carrega arquivo inteiro na RAM antes de truncar (Risco de OOM Crash / DoS). | Checar tamanho prévio com `stat().st_size` e ler no máximo `max_chars` via stream. |
| **SEC-04** | **ALTO** | `actions/desktop.py:126` | `winreg` exposto no sandbox do `exec()`. | Remover `winreg` do sandbox ou fornecer funções restritas com lista fechada de chaves. |
| **SEC-05** | **ALTO** | `actions/computer_settings.py:204, 233` e `dashboard/server.py:176` | `shell=True` presente em chamadas `subprocess.run()`. | Refatorar para `shell=False` com lista de argumentos (`xrandr` nativo e `netsh` sem script bat). |
| **SEC-06** | **ALTO** | `actions/code_helper.py:62, 83` e `actions/file_processor.py:789` | Ações aceitam e processam caminhos arbitrários no disco sem validação `_SAFE_ROOTS`. | Confinar leitura e gravação a raízes seguras permitidas (`_is_safe_path`). |
| **SEC-07** | **ALTO** | `actions/dev_agent.py:347` | `_open_vscode` despacha comandos via `cmd.exe /c code.cmd`. | Localizar e invocar diretamente o executável binário `Code.exe` (PE). |
| **SEC-08** | **MÉDIO** | `dashboard/server.py:457, 829` | Fila `_phone_audio_queue` com `maxsize=200` e descarte em cauda gerando latência de 8s. | Reduzir `maxsize` para 25, implementar *head-drop* e reduzir limite de frame para 4 KB. |
| **SEC-09** | **MÉDIO** | `memory/memory_manager.py:157` | Quarentena decidida por substring de exceção `str(e)`. | Utilizar exceções tipadas (`CorruptedDataError` vs `InvalidPasswordError`). |
| **SEC-10** | **MÉDIO** | Múltiplas ações (`code_helper`, `desktop`, `dev_agent`, etc.) | Leitura desprotegida de `config/api_keys.json` via `json.load()` em vez de `config_manager`. | Centralizar acesso exclusivamente em `memory/config_manager.py`. |
| **SEC-11** | **MÉDIO** | `actions/browser_control.py:426` | `os.startfile(url)` sem validação de esquema URI. | Validar que a URL inicia estritamente com `http://` ou `https://`. |
| **SEC-12** | **BAIXO** | `actions/desktop.py:202`, `core/llm_client.py:324`, `main.py:1173` | Logs brutos via `print()` contornando a máscara de segredos do logger. | Substituir chamadas diretas a `print()` por `_log.info()` / `_log.error()`. |
| **SEC-13** | **BAIXO** | Diversos módulos | Lints legados: imports não utilizados e f-strings sem placeholders. | Limpeza de imports e padronização com `pyflakes`. |

---

## 5. Plano Detalhado para as Próximas Etapas

### 5.1 Plano para a Etapa 6.2 — Estresse de Áudio e Backpressure
1. **Redimensionamento de Buffer e Política de Descarte:**
   - Ajustar `self._phone_audio_queue` em `dashboard/server.py` para `maxsize=25`.
   - Adicionar mecanismo de descarte em cabeça (*head drop*):
     ```python
     try:
         self._phone_audio_queue.put_nowait(chunk)
     except asyncio.QueueFull:
         try:
             self._phone_audio_queue.get_nowait()
             self._phone_audio_queue.put_nowait(chunk)
         except Exception:
             pass
     ```
2. **Hardening de Frames:**
   - Reduzir o teto de aceitação de frame WebSocket de 32 KB para 4 KB (suficiente para chunks de 40ms PCM mono 16 kHz).
3. **Bateria de Testes Automatizados de Estresse (`tests/test_audio_stress.py`):**
   - Rajada contínua de 500 frames rápidos simulando jitter e lentidão de rede.
   - Verificação de latência máxima retida (buffer < 1.0s).
   - Teste de reconexão de WebSocket sob fila cheia.
   - Verificação de ausência de vazamento de memória sob estresse.

### 5.2 Plano para a Etapa 6.3 — Empacotamento Seguro
1. **Higiene de Repositório e Distribuição:**
   - Atualizar `.gitignore` com `quarantine/`, `config/plugin_trust.json`, `memory/*.bak*`, `memory/*.enc`.
   - Garantir que nenhum arquivo de credenciais seja embutido no instalador/binário.
2. **Proteção da Chave de API no Disco:**
   - Migrar `config/api_keys.json` para armazenamento cifrado ou protegido pela DPAPI do Windows (`CryptProtectData`) / chave derivada.
3. **Validação de Build e Confinamento:**
   - Revisar manifesto de inclusão do executável (PyInstaller / cx_Freeze).
   - Garantir que binários gerados executem com privilégios de usuário comum (Least Privilege) sem requisitar elevação administrativa desnecessária.

---

## 6. Evidências de Validação do Ambiente

### 6.1 Execução Completa do Pytest (`--timeout=60`)
```
============================= test session starts =============================
platform win32 -- Python 3.14.8, pytest-9.1.1, pluggy-1.7.0 -- C:\Users\andre\mark-lv-dev-venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\andre\Desktop\Mark-LV-main\Mark-LV-main
plugins: asyncio-1.4.0, anyio-4.15.1, timeout-2.4.0
asyncio: mode=Mode.STRICT, debug=False
timeout: 60.0s
timeout method: thread
timeout func_only: False
collected 136 items

tests/test_action_loader.py::test_discover_actions_discovers_17_tools PASSED [  0%]
tests/test_action_loader.py::test_discover_actions_collision_handling PASSED [  1%]
tests/test_app_import.py::test_app_import_offscreen PASSED               [  2%]
tests/test_confirm.py::test_confirm_without_ui_bound PASSED              [  2%]
tests/test_confirm.py::test_confirm_accept PASSED                        [  3%]
tests/test_confirm.py::test_confirm_cancel PASSED                        [  4%]
tests/test_confirm.py::test_confirm_expired PASSED                       [  5%]
tests/test_crypto_store.py::test_round_trip_encryption_and_decryption PASSED [  5%]
tests/test_crypto_store.py::test_wrong_password_fails_decryption PASSED  [  6%]
tests/test_crypto_store.py::test_header_tampering_detected_via_aad PASSED [  7%]
tests/test_crypto_store.py::test_payload_tampering_detected PASSED       [  8%]
tests/test_crypto_store.py::test_truncated_file_fails_safely PASSED      [  8%]
tests/test_crypto_store.py::test_future_version_rejected PASSED          [  9%]
tests/test_crypto_store.py::test_password_rotation_rewraps_dek_without_data_corruption PASSED [ 10%]
tests/test_crypto_store.py::test_portability_move_folder PASSED          [ 11%]
tests/test_crypto_store.py::test_nonces_never_repeated PASSED            [ 11%]
tests/test_crypto_store.py::test_dek_fixed_in_session_and_nonces_unique_on_each_save PASSED [ 12%]
tests/test_crypto_store.py::test_migration_from_unencrypted_to_encrypted_with_backup PASSED [ 13%]
tests/test_crypto_store.py::test_memory_manager_load_and_save_encrypted PASSED [ 13%]
tests/test_crypto_store.py::test_memory_manager_encrypted_locked_without_password_enters_degraded_mode PASSED [ 14%]
tests/test_crypto_store.py::test_memory_manager_tampered_encrypted_file_quarantines_and_falls_back_to_bak PASSED [ 15%]
tests/test_crypto_store.py::test_memory_manager_change_password_and_backup_export_import PASSED [ 16%]
tests/test_dashboard.py::test_bind_host_default_and_with_flag PASSED     [ 16%]
tests/test_dashboard.py::test_login_rate_limiting_and_unblock PASSED     [ 17%]
tests/test_dashboard.py::test_auto_login_rate_limiting PASSED            [ 18%]
tests/test_dashboard.py::test_session_token_expiration PASSED            [ 19%]
tests/test_dashboard.py::test_device_token_expiration PASSED             [ 19%]
tests/test_dashboard.py::test_ensure_network_access_no_calls_when_lan_disabled PASSED [ 20%]
tests/test_dashboard.py::test_command_endpoint_plaintext_and_enc PASSED  [ 21%]
tests/test_desktop_safe.py::test_exec_disabled_by_default_refuses PASSED [ 22%]
tests/test_desktop_safe.py::test_task_action_directs_to_computer_control PASSED [ 22%]
tests/test_desktop_safe.py::test_dangerous_patterns_blocked_when_exec_enabled PASSED [ 23%]
tests/test_desktop_safe.py::test_sandbox_excludes_ctypes_and_getattr PASSED [ 24%]
tests/test_desktop_safe.py::test_code_length_limit PASSED                [ 25%]
tests/test_desktop_safe.py::test_confirm_gate_when_exec_enabled PASSED   [ 25%]
tests/test_desktop_safe.py::test_execution_timeout PASSED                [ 26%]
tests/test_desktop_safe.py::test_native_desktop_actions_work PASSED      [ 27%]
tests/test_exec_guard.py::test_open_app_refuses_unsafe_characters PASSED [ 27%]
tests/test_exec_guard.py::test_open_app_uri_protocol PASSED              [ 28%]
tests/test_exec_guard.py::test_open_app_executable_shell_false PASSED    [ 29%]
tests/test_exec_guard.py::test_open_vscode_cmd_and_shell_false PASSED    [ 30%]
tests/test_exec_guard.py::test_run_project_unsafe_and_allowlist PASSED   [ 30%]
tests/test_exec_guard.py::test_run_project_gate_without_hud PASSED       [ 31%]
tests/test_exec_guard.py::test_run_project_gate_with_hud_and_resolve PASSED [ 32%]
tests/test_exec_guard.py::test_install_dependencies_regex_validation PASSED [ 33%]
tests/test_exec_guard.py::test_install_dependencies_gate PASSED          [ 33%]
tests/test_exec_guard.py::test_code_helper_run_file_unsafe_and_gate PASSED [ 34%]
tests/test_exec_hardening.py::test_open_vscode_refuses_cmd_metacharacters PASSED [ 35%]
tests/test_exec_hardening.py::test_run_project_refuses_inline_code_flags PASSED [ 36%]
tests/test_exec_hardening.py::test_run_project_python_module_allowlist PASSED [ 36%]
tests/test_exec_hardening.py::test_run_project_refuses_script_outside_project_dir PASSED [ 37%]
tests/test_exec_hardening.py::test_run_project_refuses_npx_without_no_install PASSED [ 38%]
tests/test_exec_hardening.py::test_run_project_handles_quoted_arguments_with_spaces PASSED [ 38%]
tests/test_exec_hardening.py::test_sanitize_project_name_and_confinement PASSED [ 39%]
tests/test_exec_hardening.py::test_confirm_detail_full_command_and_directory PASSED [ 40%]
tests/test_forget_gate.py::test_forget_memory_without_ui_bound_refuses_deletion PASSED [ 41%]
tests/test_forget_gate.py::test_forget_memory_requests_confirmation_with_detail_and_value PASSED [ 41%]
tests/test_forget_gate.py::test_forget_memory_accept_executes_deletion PASSED [ 42%]
tests/test_forget_gate.py::test_forget_memory_cancel_preserves_entry PASSED [ 43%]
tests/test_forget_gate.py::test_forget_nonexistent_key_returns_not_found_without_gate PASSED [ 44%]
tests/test_logger.py::test_mask_sensitive_patterns PASSED                [ 44%]
tests/test_logger.py::test_logger_file_output_and_secret_redaction PASSED [ 45%]
tests/test_logger.py::test_logger_works_with_none_stdout PASSED          [ 46%]
tests/test_logger.py::test_rotating_handler_configuration PASSED         [ 47%]
tests/test_logger.py::test_exception_hooks PASSED                        [ 47%]
tests/test_memory_atomic.py::test_truncated_memory_followed_by_save_does_not_wipe_original PASSED [ 48%]
tests/test_memory_atomic.py::test_corrupt_memory_restores_from_bak PASSED [ 49%]
tests/test_memory_atomic.py::test_corrupt_memory_without_bak_enters_degraded_mode_blocks_save PASSED [ 50%]
tests/test_memory_atomic.py::test_memory_schema_version_and_migration PASSED [ 50%]
tests/test_memory_atomic.py::test_unknown_schema_version_enters_degraded_mode PASSED [ 51%]
tests/test_memory_atomic.py::test_config_manager_uses_save_atomic_without_touching_real_keys PASSED [ 52%]
tests/test_memory_atomic.py::test_nested_lock_pop_load_save_no_deadlock PASSED [ 52%]
tests/test_memory_atomic.py::test_degraded_mode_hud_message_informs_quarantine_path PASSED [ 53%]
tests/test_memory_manager.py::test_value_length_truncation PASSED        [ 54%]
tests/test_memory_manager.py::test_update_memory_truncates_and_saves_to_tmp PASSED [ 55%]
tests/test_memory_manager.py::test_memory_trim_to_limit PASSED           [ 55%]
tests/test_payload_guard.py::test_payload_guard_rejects_giant_body PASSED [ 56%]
tests/test_payload_guard.py::test_payload_guard_rejects_invalid_json PASSED [ 57%]
tests/test_payload_guard.py::test_payload_guard_rejects_wrong_types PASSED [ 58%]
tests/test_payload_guard.py::test_payload_guard_rejects_extra_fields PASSED [ 58%]
tests/test_payload_guard.py::test_payload_guard_rejects_oversized_strings PASSED [ 59%]
tests/test_payload_guard.py::test_payload_guard_rejects_extreme_nesting PASSED [ 60%]
tests/test_dashboard.py::test_dashboard_login_rejects_oversized_and_extra_fields PASSED [ 61%]
tests/test_dashboard.py::test_dashboard_command_rejects_invalid_types_and_missing_content PASSED [ 61%]
tests/test_dashboard.py::test_dashboard_websocket_rejects_giant_frames PASSED [ 62%]
tests/test_payload_guard.py::test_tool_args_validation_checks_types_and_required_fields PASSED [ 63%]
tests/test_payload_guard.py::test_error_sanitization_does_not_leak_paths_or_stack_traces PASSED [ 63%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[] PASSED  [ 64%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[null] PASSED [ 65%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[[]] PASSED [ 66%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[12345] PASSED [ 66%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin["plain string"] PASSED [ 67%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{\x00}] PASSED [ 68%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{"pin": "\u202e\u2066reversed\u2069"}] PASSED [ 69%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{"pin": NaN}] PASSED [ 69%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{"pin": Infinity}] PASSED [ 70%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{"pin": {"nested": "value"}}] PASSED [ 71%]
tests/test_payload_guard.py::test_payload_guard_fuzz_login_pin[{"pin": ["a", "b", "c"]}] PASSED [ 72%]
tests/test_payload_guard.py::test_jarvis_live_execute_tool_rejects_invalid_args PASSED [ 72%]
tests/test_plugin_sandbox.py::test_plugin_cannot_read_api_keys_from_environ PASSED [ 73%]
tests/test_plugin_sandbox.py::test_plugin_reading_config_api_keys_json_via_relative_path PASSED [ 74%]
tests/test_plugin_sandbox.py::test_plugin_reading_config_api_keys_by_absolute_path_is_blocked_by_audit_hook PASSED [ 75%]
tests/test_plugin_sandbox.py::test_plugin_sandbox_partial_isolation_allows_other_disk_reads PASSED [ 75%]
tests/test_plugin_sandbox.py::test_plugin_exceeding_timeout_is_killed_and_disabled PASSED [ 76%]
tests/test_plugin_sandbox.py::test_plugin_printing_secrets_is_masked_in_logs PASSED [ 77%]
tests/test_plugin_sandbox.py::test_plugin_trust_hash_and_tamper_detection PASSED [ 77%]
tests/test_plugin_sandbox.py::test_plugin_entrypoint_outside_plugins_dir_is_rejected PASSED [ 78%]
tests/test_plugin_sandbox.py::test_plugin_with_invalid_manifest_is_rejected PASSED [ 79%]
tests/test_plugins_template.py::test_template_plugin_validation PASSED   [ 80%]
tests/test_plugins_template.py::test_template_plugin_run PASSED          [ 80%]
tests/test_prompt_safety.py::test_wrap_untrusted_delimiters_and_warning PASSED [ 81%]
tests/test_prompt_safety.py::test_wrap_untrusted_neutralizes_delimiter_collision PASSED [ 82%]
tests/test_prompt_safety.py::test_wrap_untrusted_strips_control_characters PASSED [ 83%]
tests/test_prompt_safety.py::test_wrap_untrusted_enforces_max_length PASSED [ 83%]
tests/test_prompt_safety.py::test_wrap_untrusted_neutralizes_role_markers PASSED [ 84%]
tests/test_session_summary_with_prompt_injection_is_wrapped PASSED       [ 85%]
tests/test_prompt_safety.py::test_memory_format_for_prompt_is_wrapped PASSED [ 86%]
tests/test_prompt_safety.py::test_logger_masks_senha_and_dek PASSED      [ 86%]
tests/test_safe_io.py::test_save_atomic_creates_file_and_backup PASSED   [ 87%]
tests/test_safe_io.py::test_save_atomic_crash_before_replace_preserves_original PASSED [ 88%]
tests/test_safe_io.py::test_load_json_safe_rejects_empty_file PASSED     [ 88%]
tests/test_safe_io.py::test_load_json_safe_rejects_truncated_json PASSED [ 89%]
tests/test_safe_io.py::test_load_json_safe_rejects_binary_null_bytes PASSED [ 90%]
tests/test_safe_io.py::test_load_json_safe_rejects_oversized_file PASSED [ 91%]
tests/test_safe_io.py::test_load_json_safe_rejects_extreme_nesting PASSED [ 91%]
tests/test_safe_io.py::test_load_json_safe_rejects_nan_and_infinity PASSED [ 92%]
tests/test_safe_io.py::test_load_json_safe_rejects_duplicate_keys PASSED [ 93%]
tests/test_safe_io.py::test_quarantine_moves_corrupt_file_with_timestamp PASSED [ 94%]
tests/test_safe_io.py::test_validate_path_rejects_traversal_and_windows_reserved_names PASSED [ 94%]
tests/test_session_utils.py::test_classify_live_error_bad_key_precedence PASSED [ 95%]
tests/test_session_utils.py::test_classify_live_error_table PASSED       [ 96%]
tests/test_session_utils.py::test_supervised_restarts_and_does_not_cancel_sibling PASSED [ 97%]
tests/test_session_utils.py::test_supervised_cancelled_error_propagates PASSED [ 97%]
tests/test_session_utils.py::test_supervised_returns_on_normal_exit PASSED [ 98%]
tests/test_session_utils.py::test_supervised_backoff_capped_at_60s PASSED [ 99%]
tests/test_session_utils.py::test_supervised_backoff_resets_after_60s_stable PASSED [100%]

====================== 136 passed, 3 warnings in 33.35s =======================
```

### 6.2 Execução do Pyflakes no Repositório
```
C:\Users\andre\mark-lv-dev-venv\Scripts\python.exe -m pyflakes actions config core dashboard memory plugins tests ui.py main.py
```
*Resultado:*
- Módulos refatorados nas etapas de segurança (`core/safe_io.py`, `core/logger.py`, `core/crypto_store.py`, `memory/memory_manager.py`, `core/plugin_loader.py`, `core/plugin_runner.py`, `core/plugin_trust.py`, `core/payload_guard.py`): **0 advertências (100% limpo)**.
- Módulos legados do repositório base (`actions/*.py`, `ui.py`): advertências identificadas relativas a imports não utilizados e f-strings sem interpolação, registradas para saneamento no plano da etapa 6.3.
