# JARVIS MARK LV — ARQUITETURA E DESENHO DO MOTOR DE ROTINAS (V1)

**Documento:** `docs/ROUTINES_DESIGN.md`  
**Etapa:** 4.0 — Auditoria e Desenho do Motor de Rotinas  
**Data:** 24 de Outubro de 2026  
**Status:** Proposta Técnica Arquitetural (Sem código implementado nesta etapa)

---

## 1. Objetivo e Escopo da Versão 1 (v1)

### 1.1 Objetivo
Prover ao JARVIS MARK LV a capacidade de orquestrar sequências determinísticas e auditáveis de ferramentas pré-existentes disparadas por gatilhos temporais, eventos de sistema, inicialização ou comandos de voz, garantindo segurança estrita, semântica declarativa e compatibilidade plena com os modos online, offline e headless.

### 1.2 O que entra na v1
- **Orquestrador Declarativo:** Execução sequencial de ferramentas registradas em `core.action_loader` e `main.TOOL_DECLARATIONS`.
- **Gatilhos Suportados:**
  - `boot`: Disparo único no arranque após a inicialização estável da aplicação.
  - `schedule`: Agendamento cron/horário (diário, dias úteis, semanal, horário específico com timezone UTC-3).
  - `voice_intent`: Frases de disparo semântico mapeadas via `core.semantic_intent`.
  - `system_event`: Eventos discretos de hardware/rede (bateria baixa, rede restabelecida, queda de internet).
  - `manual`: Execução sob demanda via voz ou dashboard.
- **Portões de Confirmação Obrigatórios:** Qualquer ação externa, destrutiva ou de alteração de sistema permanece rigidamente sob o portão de confirmação de `core.confirm` (`confirm.request` / `confirm.gate_external_action`).
- **Modo Dry-Run:** Capacidade de simular e validar o plano de execução de uma rotina sem emitir chamadas externas ou alterações de estado.
- **Armazenamento Declarativo:** Persistência atômica em arquivo JSON com esquema estrito de validação.
- **Kill Switch Dedicado:** Parada de emergência instantânea por comando de voz e atalho global.

### 1.3 O que fica fora da v1 (Escopo Futuro)
- Execução de scripts ou código Python arbitrário dentro das rotinas (proibido por segurança).
- Concorrência paralela entre passos da mesma rotina (apenas sequencial determinístico na v1).
- Condicionais dinâmicas aninhadas complexas (ex: `if/else` ramificado em grafo arbitrário); a v1 avalia apenas pré-condições de entrada.
- Criação autônoma não supervisionada de rotinas pelo modelo sem aprovação explícita do usuário.
- Sincronização em nuvem de rotinas (apenas armazenamento local no host).

---

## 2. Inventário de Recursos Reaproveitáveis e Lacunas

Auditoria baseada estritamente na implementação atual do repositório:

| Módulo / Arquivo | Componente / Linha | Estado Atual | Função e Mecanismo Reaproveitável |
| :--- | :--- | :---: | :--- |
| [`core/task_manager.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/task_manager.py) | `TaskManager`, `TaskStep` (L46) | **Confirmado** | Gerenciamento de ciclo de vida (`start`, `complete`, `cancel`), cancelamento cooperativo (`TaskCancelledError`) e rastreabilidade de passos. |
| [`core/task_persistence.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/task_persistence.py) | `save_persisted_task` (L85) | **Confirmado** | Sanitização de dados (`sanitize_task_data`), chaves de idempotência (`make_idempotency_key`) e escrita atômica segura. |
| [`core/confirm.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/confirm.py) | `request` (L83), `gate_external_action` (L220) | **Confirmado** | Portão centralizado de confirmação humana no HUD e modo headless para operações sensíveis e externas. |
| [`core/undo.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/undo.py) | `undo_stack` (L35-L131) | **Confirmado** | Registro de reversão para arquivos movidos, configurações e abas abertas; marcação de passos irreversíveis. |
| [`core/action_loader.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/action_loader.py) | `ActionRegistry` (L70) | **Confirmado** | Despacho seguro de ações com validação de esquema JSON (`_validate`) e injeção controlada de contexto. |
| [`core/briefing_data.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/briefing_data.py) | `BriefingData` (L133) | **Confirmado** | Coleta estruturada de clima (`fetch_weather_sync`), notícias e data local com gestão de cache. |
| [`core/spotify_launcher.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/spotify_launcher.py) | `launch_spotify_early` (L80) | **Confirmado** | Abertura precoce no boot, detecção de reprodução (`is_spotify_playing`) e atenuação (`duck_spotify_volume`). |
| [`core/connectivity_monitor.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/connectivity_monitor.py) | `ConnectivityMonitor` (L194) | **Confirmado** | Sinais de conectividade local, internet e gateway de IA para alimentar pré-condições de rede. |
| [`core/clap_detector.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/clap_detector.py) | `ClapDetector` (L39) | **Confirmado** | Detecção acústica de palmas em worker de background para gatilho alternativo de despertar. |
| [`core/hotkey.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/hotkey.py) | `EmergencyStopHotkey` (L185) | **Confirmado** | Atalho de teclado de baixo nível para cancelamento global de tarefas ativas e fala. |
| [`actions/system_monitor.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/system_monitor.py) | `get_system_status` (L118) | **Confirmado** | Leitura de CPU, RAM, GPU e bateria para avaliação de pré-condições do sistema. |
| [`actions/reminder.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/reminder.py) | `set_reminder` (L110) | **Confirmado** | Interação com Task Scheduler do Windows; agendador externo isolado. |
| [`actions/proactive.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/proactive.py) | `ProactiveEngine` (L9) | **Confirmado** | Loop periódico leve em background sugerindo ações com base em ociosidade e contexto. |
| [`actions/window_manager.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/window_manager.py) | Win32 Layouts (L153) | **Confirmado** | Organização e mosaico de janelas de aplicativos no desktop via APIs nativas. |
| `plugins/` & `core/plugin_loader.py` | `PluginRegistry` | **Confirmado** | Execução isolada em subprocesso com assinatura SHA-256 e contrato declarativo. |
| **Dispatcher em `main.py`** | `_execute_tool` (L1693) | **Confirmado** | Despacho centralizado de ferramentas com timeouts explícitos (`TOOL_TIMEOUTS`) e política offline segura. |

### 2.1 Lacunas Identificadas
1. **Ausência de Agendador Interno Unificado:** O JARVIS atualmente delega lembretes ao `schtasks.exe` do Windows (`actions/reminder.py`) e possui loops ad-hoc em threads/tasks (`ProactiveEngine`, `ConnectivityMonitor`). Não há um motor assíncrono interno para agendamentos recorrentes (cron/intervalos) de múltiplos passos no mesmo processo.
2. **Ausência de Validação de Dependência de Passos:** As ferramentas atuais operam de forma isolada via chamadas de turno do Gemini Live. Falta uma estrutura que encadeie a saída de um passo como entrada do passo seguinte de forma tipada e segura.
3. **Ausência de Registro de Estado de Rotinas:** Falta um ledger persistente que memorize a última execução de cada rotina, impedindo execuções duplicadas após crash, reinicialização ou reconexão do WebSocket.

---

## 3. Classificação de Risco das Ferramentas Disponíveis

Auditoria completa das 28 ferramentas registradas no JARVIS MARK LV, classificadas pelo seu efeito operacional real:

| Ferramenta | Origem | Parâmetros | Efeito Real | Classificação de Risco | Status de Confirmação |
| :--- | :--- | :--- | :--- | :---: | :--- |
| `get_current_time` | Built-in (`main.py`) | `{}` | Leitura de data/hora local | **Somente Leitura** | Execução direta sem confirmação |
| `system_status` | Built-in (`main.py`) | `{}` | Métricas de CPU, RAM, GPU, temp | **Somente Leitura** | Execução direta sem confirmação |
| `recall_memory` | Built-in (`main.py`) | `query` (opc) | Busca local em arquivo de memória | **Somente Leitura** | Execução direta sem confirmação |
| `screen_process` | Built-in (`main.py`) | `text` (obrig), `angle` | Captura tela ou webcam para visão | **Somente Leitura** | Execução direta com cooldown de 4s |
| `weather_report` | `actions/` | `city` (obrig) | Consulta API pública de clima | **Somente Leitura** | Execução direta sem confirmação |
| `web_search` | `actions/` | `query` (obrig), `mode`, `items`, `aspect` | Consulta web via motor de busca | **Somente Leitura** | Execução direta sem confirmação |
| `flight_finder` | `actions/` | `origin`, `destination`, `date` (obrig) | Consulta Google Flights | **Somente Leitura** | Execução direta sem confirmação |
| `close_camera` | Built-in (`main.py`) | `{}` | Fecha janela de preview da câmera | **Reversível** | Execução direta sem confirmação |
| `manage_clap_detector` | Built-in (`main.py`) | `action` (obrig), `claps_needed`, `volume_threshold` | Altera configuração local de palmas | **Reversível** | Persistência de config local |
| `save_memory` | Built-in (`main.py`) | `category`, `key`, `value` (obrig) | Salva fato na memória em disco | **Reversível** | Reversível via `forget_memory` |
| `manage_monitor` | Built-in (`main.py`) | `action` (obrig), `topic` | Adiciona/remove monitoramento | **Reversível** | Modifica lista local de tópicos |
| `undo` | Built-in (`main.py`) | `action` (opc) | Reverte a última ação da pilha | **Reversível** | Executa rollback registrado |
| `reminder` | `actions/` | `date`, `time`, `message` (obrig) | Agenda notificação no SO | **Reversível** | Removível via comando de tarefas |
| `window_manager` | `actions/` | `action` (obrig), `count`, `layout`, `app_names`, `monitor` | Reorganiza/dimensiona janelas | **Reversível** | Reposicionamento via Win32 API |
| `open_app` | `actions/` | `app_name` (obrig) | Lança executável/aplicativo | **Reversível** | Abertura de processo de usuário |
| `video_player` | `actions/` | `action` (obrig), `source` | Controle de mídia/vídeo local | **Reversível** | Reprodução de mídia |
| `youtube_video` | `actions/` | `action`, `query`, `url`, `save`, `region` | Busca ou toca vídeo no YouTube | **Reversível / Mista** | Leitura (resumo) ou abertura de aba |
| `shutdown_jarvis` | Built-in (`main.py`) | `{}` | Encerra processo da aplicação | **Externa / Irreversível** | Ação crítica direta de encerramento |
| `computer_settings` | `actions/` | `action`, `description`, `value` | Altera volume/brilho ou desliga PC | **Externa / Irreversível** | Comandos destrutivos exigem `confirm.request` |
| `desktop_control` | `actions/` | `action` (obrig), `path`, `url`, `mode`, `task` | Organiza arquivos ou executa script | **Externa / Irreversível** | Ações de execução exigem `confirm.request` |
| `computer_control` | `actions/` | `action` (obrig), `text`, `x`, `y`, `keys`, `key`, etc. | Digitação e cliques no desktop | **Externa / Irreversível** | Automação direta sobre o host |
| `browser_control` | `actions/` | `action` (obrig), `url`, `selector`, `text`, etc. | Automação web via Playwright | **Externa / Irreversível** | Interação ativa com formulários web |
| `send_message` | `actions/` | `receiver`, `message_text`, `platform` (obrig) | Envia mensagem WhatsApp/Telegram | **Externa / Irreversível** | Protegida por `confirm.gate_external_action` |
| `file_controller` | `actions/` | `action` (obrig), `path`, `content`, `destination`, etc. | Cria, move, escreve ou deleta arquivos | **Externa / Irreversível** | Deleção/escrita sob `confirm.gate_external_action` |
| `file_processor` | `actions/` | `action`, `file_path`, `instruction`, etc. | Processa/converte arquivos locais | **Externa / Irreversível** | Modificação física de arquivos |
| `code_helper` | `actions/` | `action` (obrig), `code`, `file_path`, etc. | Escreve e executa código shell | **Externa / Irreversível** | Execução protegida por `confirm.request` |
| `dev_agent` | `actions/` | `description` (obrig), `language`, `project_name` | Cria projetos e roda comandos CLI | **Externa / Irreversível** | Terminal protegido por `confirm.request` |
| `game_updater` | `actions/` | `action`, `game_name`, `platform`, `shutdown_when_done` | Baixa/atualiza jogos Steam/Epic | **Externa / Irreversível** | Disparo de downloads pesados |

---

## 4. Modelo de Rotina Proposto

Uma rotina é uma estrutura puramente declarativa serializada em JSON:

```json
{
  "id": "morning_briefing",
  "name": "Briefing Matinal e Preparação",
  "description": "Informa previsão do tempo, data/hora e organiza a área de trabalho",
  "enabled": true,
  "trigger": {
    "type": "schedule",
    "schedule": "07:30",
    "days_of_week": ["mon", "tue", "wed", "thu", "fri"],
    "timezone": "America/Fortaleza"
  },
  "conditions": {
    "require_online": true,
    "min_battery_percent": 20,
    "allow_while_muted": false
  },
  "cooldown_seconds": 3600,
  "on_error": "continue",
  "steps": [
    {
      "step_id": "step_1_time",
      "tool": "get_current_time",
      "parameters": {},
      "timeout_s": 8.0,
      "speak_output": true
    },
    {
      "step_id": "step_2_weather",
      "tool": "weather_report",
      "parameters": {"city": "São Luís"},
      "timeout_s": 25.0,
      "speak_output": true
    },
    {
      "step_id": "step_3_layout",
      "tool": "window_manager",
      "parameters": {"action": "tile", "layout": "side_by_side", "count": 2},
      "timeout_s": 15.0,
      "speak_output": false
    }
  ]
}
```

### 4.1 Componentes do Modelo
1. **Gatilhos (`trigger`):**
   - `type="boot"`: Executa após `X` segundos do boot estável.
   - `type="schedule"`: Horário formatado `HH:MM` com filtro de dias da semana (`days_of_week`).
   - `type="voice_intent"`: Expressão semântica associada (ex: `"iniciar modo trabalho"`).
   - `type="system_event"`: Evento discreto (`battery_low`, `network_restored`, `clap_double`).
   - `type="manual"`: Somente acionamento sob demanda.
2. **Pré-Condições (`conditions`):**
   - `require_online` (booleano): Se exige conectividade confirmada por `core.connectivity_monitor`.
   - `min_battery_percent` (inteiro 0–100): Se exige bateria acima de um limiar.
   - `allow_while_muted` (booleano): Se permite execução com interface em modo mudo.
   - `window_time_start` e `window_time_end`: Janela de permissão horária para execução.
3. **Passos (`steps`):**
   - Lista ordenada de ferramentas registradas. Cada passo define obrigatoriamente: `step_id`, `tool`, `parameters`, `timeout_s` e `speak_output`.
4. **Política de Falha por Passo (`on_error`):**
   - `abort`: Interrompe imediatamente a rotina e notifica o usuário.
   - `continue`: Registra aviso no log e avança para o próximo passo independente.
5. **Limitação de Frequência (`cooldown_seconds`):**
   - Intervalo mínimo obrigatório entre duas execuções consecutivas da mesma rotina para prevenir loops espúrios.

---

## 5. Arquitetura de Segurança e Salvaguardas

1. **Portão de Confirmação Inegociável:**
   - O motor de rotinas **nunca** executa diretamente ações classificadas como "Externa / Irreversível" sem invocar o fluxo de confirmação existente (`confirm.request` / `confirm.gate_external_action`).
   - Se uma rotina agendada de fundo tentar disparar uma ferramenta irreversível (ex: exclusão de arquivos ou shutdown), ela posta a solicitação no HUD de confirmação e aguarda. Se expirar sem aprovação do usuário, o passo é abortado com segurança.
2. **Modo Dry-Run Nativo:**
   - O motor suporta `execute_routine(routine_id, dry_run=True)`.
   - No modo dry-run, o motor valida o JSON Schema de todas as ferramentas da sequência, avalia as pré-condições, simula a passagem de parâmetros e gera um relatório auditável sem acionar os handlers reais de execução.
3. **Desativação Segura por Padrão:**
   - Rotinas importadas ou criadas nascem desativadas (`"enabled": false`), exigindo ativação deliberada pelo usuário.
4. **Kill Switch Global ("Pare todas as rotinas"):**
   - Disparo por voz: Reconhecimento imediato via [`core/semantic_intent.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/semantic_intent.py) (`TASK_CANCEL` / `EMERGENCY_STOP`).
   - Disparo por hardware: Acionamento pelo atalho global [`core/hotkey.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/hotkey.py) (`EmergencyStopHotkey`).
   - Efeito: Cancela cooperativamente a rotina ativa em execução via `task_manager.cancel()`, zera o agendamento em curso e emite confirmação de parada.
5. **Proibição de Código Arbitrário:**
   - O motor aceita apenas identificadores estritos presentes no dicionário de ferramentas registradas (`ActionRegistry` e `TOOL_DECLARATIONS`). Nomes arbitrários, comandos bash, chamadas Python diretas ou módulos desconhecidos são sumariamente rejeitados na validação.
6. **Compatibilidade Offline e Headless:**
   - Compatível com [`core/headless_ui.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/headless_ui.py): no modo headless, mensagens de voz são roteadas para fala sintetizada ou log, e confirmações usam os handlers headless já validados.
   - Sob modo offline, passos que requerem rede são bloqueados previamente pelo avaliador de política [`core/offline_policy.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/offline_policy.py).

---

## 6. Persistência e Esquema de Dados

### 6.1 Localização e Armazenamento
- Arquivo proposto: `config/routines.json` (mantido estritamente fora do rastreamento do Git via `.gitignore`).
- Histórico e Ledger de Execução: `memory/routines_ledger.json` (armazena timestamp da última execução, status e erros para garantir idempotência após reinicializações).

### 6.2 Escrita Atômica
- A gravação de rotinas reutiliza o padrão de persistência atômica homologado em [`core/task_persistence.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/task_persistence.py) e `memory/memory_manager.py`:
  1. Serialização em memória e validação formal de esquema JSON.
  2. Gravação em arquivo temporário no mesmo volume de disco (`config/routines.json.tmp`).
  3. Flush de buffer do sistema operacional e `os.replace` atômico sobre o arquivo de destino.
  4. Quarentena e restauração automática a partir de backup em caso de corrupção de leitura.

### 6.3 Tratamento Criptográfico
- Conforme homologado na Etapa 5.7 (`memory/crypto.py`), dados sensíveis do usuário utilizam criptografia de envelope.
- As definições de rotinas conterão apenas parâmetros operacionais de ferramentas (ex: cidades, nomes de janelas, horários). Segredos, senhas e tokens de autenticação **não** são armazenados no JSON de rotinas; as ferramentas continuam obtendo suas credenciais de `config/api_keys.json` através dos mecanismos oficiais do sistema.

---

## 7. Integração com o Loop Principal (`main.py`)

```
   ┌────────────────────────────────────────────────────────┐
   │                    JarvisLive.run()                    │
   └───────────────────────────┬────────────────────────────┘
                               │
                async with asyncio.TaskGroup() as tg:
                               │
       ┌───────────────────────┼────────────────────────┐
       ▼                       ▼                        ▼
┌──────────────┐      ┌─────────────────┐      ┌─────────────────┐
│ Gemini Live  │      │ Background Svc  │      │ Routines Engine │
│  WebSocket   │      │ (Proactive/Mon) │      │  Worker Task    │
└──────────────┘      └─────────────────┘      └────────┬────────┘
                                                        │
                              Avalia Gatilhos / Cooldown / Pré-Condições
                                                        │
                                                        ▼
                                         ┌─────────────────────────────┐
                                         │       _tool_in_flight?      │
                                         └──────────────┬──────────────┘
                                                        │
                                        NÃO ────────────┴──────────── SIM: Aguarda término
                                         │
                                         ▼
                                ┌─────────────────┐
                                │  _execute_tool  │ (Com portão de confirmação
                                └─────────────────┘  e TaskManager isolado)
```

1. **Ciclo de Vida no `TaskGroup`:**
   - O motor de rotinas roda como uma task assíncrona supervisionada (`tg.create_task(supervised("routines_engine", self._run_routines_engine, ...))`) dentro do loop principal em `main.py`, iniciando somente após a confirmação do boot.
2. **Prevenção de Conflito com Gemini Live:**
   - O motor verifica o estado do canal antes de despachar qualquer ferramenta. Se `self._tool_in_flight == True` ou se o JARVIS estiver respondendo ativamente a uma interação humana de voz, a execução do passo da rotina é postergada cooperativamente.
3. **Respeito ao Barge-In e Stop Detector:**
   - Falas disparadas por passos de rotinas utilizam o worker de saída com identificação de canal, garantindo que o usuário possa interromper o áudio da rotina a qualquer momento via barge-in sem afetar a integridade do agendador.

---

## 8. Interface por Voz e Dashboard

### 8.1 Novas Ferramentas de Voz para o Modelo (A implementar na Fase 4.3)
1. `manage_routine`:
   - Parâmetros: `action` ("list" | "run" | "enable" | "disable" | "status"), `routine_id` (opcional), `dry_run` (booleano opcional).
   - Descrição: Consulta, ativa, desativa ou dispara a execução de uma rotina pré-configurada.

### 8.2 Integração no Dashboard Local (A implementar na Fase 4.5)
- Adição de card dedicado "Rotinas Automatizadas" em `dashboard/static/app.html`.
- Exibição de lista de rotinas com:
  - Toggle liga/desliga de ativação imediata.
  - Indicador do próximo disparo agendado e timestamp do último disparo.
  - Botão de "Executar Agora" e botão de "Dry-Run".
  - Log resumido dos últimos resultados.

---

## 9. Plano de Fases de Implementação e Critérios de Aceite

| Fase | Escopo Técnico | Arquivos Prováveis | Riscos Principais | Critério de Aceite Formal |
| :---: | :--- | :--- | :--- | :--- |
| **4.1** | Motor central (`core/routine_engine.py`), validação de esquema, persistência atômica e modo dry-run. | `core/routine_engine.py`<br>`tests/test_routine_engine.py` | Corrupção de JSON; bloqueio de thread no parse. | 100% de cobertura nos testes unitários do motor; validação atômica de escrita aprovada; dry-run funcional. |
| **4.2** | Gatilhos de horário (relógio/cron) e gatilho de boot; controle de cooldown e ledger. | `core/routine_engine.py`<br>`tests/test_routine_scheduler.py` | Drift de relógio; disparo repetido em loops. | Testes com relógio simulado (`freezegun`/mock) comprovando respeito estrito a intervalos e fusos. |
| **4.3** | Ferramenta `manage_routine` exposta ao modelo e integração com `main.py` e `TaskGroup`. | `main.py`<br>`actions/routine_action.py`<br>`tests/test_routine_action.py` | Concorrência com `_execute_tool`; travamento do loop. | Execução de rotina via comando de voz sem interferência na sessão Live; kill switch interrompendo em < 500 ms. |
| **4.4** | Gatilhos de eventos de sistema (queda de rede, bateria, reconexão de hardware). | `core/connectivity_monitor.py`<br>`core/routine_engine.py` | Falsos positivos por ruído transitório de telemetria. | Disparo determinístico apenas após confirmação estabilizada do evento de hardware. |
| **4.5** | Interface no Dashboard (PWA/HTML) com toggles de controle e telemetria de status. | `dashboard/server.py`<br>`dashboard/static/app.html`<br>`tests/test_dashboard_routines.py` | Dessincronização de estado entre UI web e backend. | Toggle de ativação e disparo manual refletidos em tempo real na interface web e persistidos no disco. |

---

## 10. Exemplos de Rotinas da v1 (Somente Leitura e Baixo Risco)

### Exemplo 1: Briefing Matinal Completo
- **Gatilho:** Diário às 07:30 (dias úteis) ou no primeiro boot da manhã.
- **Passos:**
  1. `get_current_time` (informa data, hora e saudação).
  2. `weather_report` (cidade: São Luís; informa previsão).
  3. `system_status` (verifica integridade de CPU, RAM e bateria).
  4. `web_search` (resumo de manchetes tecnológicas).
- **Risco:** Mínimo (100% Somente Leitura).

### Exemplo 2: Modo Trabalho / Produtividade
- **Gatilho:** Comando de voz ("iniciar modo trabalho") ou botão manual no dashboard.
- **Passos:**
  1. `open_app` (app: "Visual Studio Code").
  2. `open_app` (app: "Google Chrome").
  3. `window_manager` (action: "tile", layout: "side_by_side", count: 2).
  4. `computer_settings` (action: "volume", value: "30").
- **Risco:** Baixo (Reversível; organização de ambiente local).

### Exemplo 3: Modo Foco / Concentração
- **Gatilho:** Comando de voz ("modo foco").
- **Passos:**
  1. `computer_settings` (action: "volume", value: "15").
  2. `manage_clap_detector` (action: "disable").
  3. `window_manager` (action: "maximize_active").
- **Risco:** Baixo (Reversível).

### Exemplo 4: Encerramento do Dia
- **Gatilho:** Horário diário (23:00) ou voz ("encerrar o dia").
- **Passos:**
  1. `system_status` (coleta resumo final de métricas).
  2. `manage_clap_detector` (action: "enable", claps_needed: 2).
  3. `computer_settings` (action: "brightness", value: "20").
  4. `computer_settings` (action: "volume", value: "10").
- **Risco:** Baixo (Reversível).

---

## 11. Riscos e Questões em Aberto para Decisão

1. **Política de Despacho de Confirmação:** Se uma rotina agendada para horário em que o usuário está ausente solicitar uma ação irreversível, o portão de confirmação deve expirar por timeout com cancelamento silencioso ou emitir alerta sonoro no ambiente? *(Recomendação: timeout de 60s com cancelamento seguro e registro no log).*
2. **Persistência de Agendamento do SO vs. Motor Interno:** Devemos manter lembretes e alarmes simples delegados ao Task Scheduler do Windows (`actions/reminder.py`) e utilizar o motor interno exclusivamente para rotinas multi-passos, ou unificar tudo no motor interno? *(Recomendação: manter `reminder.py` independente para garantias do SO e usar o motor interno para as rotinas complexas).*
3. **Comportamento em Falha de Passo Intermediário:** Para passos não críticos (ex: consulta de clima offline), a rotina deve prosseguir com os passos seguintes ou abortar por completo? *(Recomendação: parâmetro declarativo `"on_error": "continue" | "abort"` definido por rotina).*
4. **Armazenamento de Rotinas:** Confirmar se `config/routines.json` permanece descompactado em texto plano para fácil inspeção do usuário ou se requer validação por hash/assinatura HMAC para impedir adulteração externa. *(Recomendação: JSON legível com validação rigorosa de JSON Schema no carregamento).*
5. **Impacto no Tempo de Boot:** Rotinas com gatilho `boot` devem aguardar um período de estabilização (ex: 15s) após o término da inicialização do Gemini Live para não competir por CPU e áudio com o briefing? *(Recomendação: atraso escalonado de segurança de 15 segundos).*

---

## 12. Decisões do Usuário (Etapa 4.1)

Com base na auditoria da Etapa 4.0, ficam homologadas as seguintes decisões diretivas para a implementação do núcleo do motor de rotinas na v1:

- **D1 (Timeout de Confirmação Humana):** Qualquer ação que exija confirmação humana sem resposta do usuário em 60 segundos é cancelada com segurança (`cancelled`), registrada no log de auditoria e sinalizada para aviso silencioso no HUD (sem emitir síntese de voz); a ação nunca é executada por timeout sob nenhuma circunstância.
- **D2 (Divisão de Responsabilidade de Agendamento):** Lembretes pontuais simples permanecem sob o Windows Task Scheduler via [`actions/reminder.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/reminder.py). O motor de rotinas interno destina-se exclusivamente a sequências multi-passos coordenadas.
- **D3 (Política de Erro Estrita por Passo):** A política padrão para passos com falha é `"on_error": "abort"`. A opção `"continue"` só é admitida se declarada explicitamente no JSON da rotina e unicamente para passos cujas ferramentas pertençam à classe de **Somente Leitura**; qualquer tentativa de declarar `"continue"` em ferramenta com efeitos colaterais ou reversível/externa é rejeitada na validação.
- **D4 (Integridade e Quarentena Automática):** Armazenamento em JSON legível acompanhado de arquivo de integridade separado (`config/routines.hash` com SHA-256/HMAC). Qualquer divergência de hash, corrupção sintática ou adulteração detectada no boot ou na recarga coloca imediatamente todas as rotinas em **quarentena** (todas desabilitadas, evento registrado em log de segurança e exigência de reaprovação explícita do usuário).
- **D5 (Proteção de Boot e Despacho Limpo):** Rotinas com gatilho de inicialização (`boot`) aguardam um atraso configurável (padrão de 15 segundos) após o estabelecimento da sessão Live e nunca disparam enquanto houver fala do assistente em curso (`speech_in_progress == True`) ou ferramenta em execução (`tool_in_flight == True`).
- **D6 (Defesa contra Prompt Injection):** Qualquer rotina criada ou alterada por comando de voz nasce obrigatoriamente desabilitada (`"enabled": false`), exigindo confirmação explícita posterior do usuário para ativação.
- **D7 (Allowlist Estrita da v1):** Apenas 13 ferramentas homologadas são aceitas pelo motor: `get_current_time`, `system_status`, `recall_memory`, `weather_report`, `web_search`, `flight_finder`, `window_manager`, `open_app`, `video_player`, `youtube_video`, `reminder`, `manage_monitor`, `save_memory`. Qualquer outra ferramenta fora dessa lista é rejeitada na validação (negar por padrão). As ferramentas `screen_process` e `close_camera` exigem adicionalmente `"allow_sensitive": true` na rotina e são proibidas em gatilhos automáticos (`boot` e `schedule`).
