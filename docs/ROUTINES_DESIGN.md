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

| Fase | Escopo Técnico | Arquivos Principais | Riscos Principais | Status / Critério de Aceite Formal |
| :---: | :--- | :--- | :--- | :--- |
| **4.1** | Motor central (`core/routine_engine.py`), validação de esquema, persistência atômica e modo dry-run. | `core/routine_engine.py`<br>`tests/test_routine_engine.py` | Corrupção de JSON; bloqueio de thread no parse. | **[CONCLUÍDA - Commit `a97792c`]** 100% de cobertura nos testes unitários do motor; validação atômica de escrita aprovada; dry-run funcional. |
| **4.2** | Gatilhos de horário (relógio/cron) e gatilho de boot; controle de cooldown e ledger. | `core/routine_scheduler.py`<br>`tests/test_routine_scheduler.py` | Drift de relógio; disparo repetido em loops. | **[CONCLUÍDA - Commit `1e3dcd1`]** Testes com relógio virtual comprovando respeito estrito a intervalos e fusos; despacho sequencial. |
| **4.3** | Endurecimento de contratos, propriedades `is_killed`/`is_quarantined` e portão de confirmação. | `core/routine_engine.py`<br>`core/routine_scheduler.py` | Acesso indevido a atributos privados; bypass de segurança. | **[CONCLUÍDA - Commit `227197d`]** Propriedades públicas estritas, recusa de booleanos soltos em produção e fail-closed auditado. |
| **4.4** | Criação de `core/routine_host.py` e amarração mínima cirúrgica no `main.py`. | `core/routine_host.py`<br>`main.py`<br>`tests/test_main_routine_wiring.py` | Concorrência com Gemini Live; estouro de linhas em main. | **[CONCLUÍDA - Commits `e4eb37d` / `3301c9e`]** Desligado por padrão (`enabled=false`); orçamento estrito de 39 linhas em `main.py`. |
| **4.5.1** | Proteção canônica de arquivos de rotinas e ledger contra mutações externas. | `actions/file_controller.py`<br>`actions/code_helper.py`<br>`actions/file_processor.py` | Mutações arbitrárias de JSON/ledger por agentes ou ferramentas. | **[CONCLUÍDA - Commit `a0de7c6`]** Interceptação defensiva canônica com 43 testes dedicados em `test_routine_file_protection.py`. |
| **4.5.2** | Fachada administrativa no host, timeouts determinísticos e serialização. | `core/routine_host.py`<br>`tests/test_routine_host.py` | Contenção de lock; timeouts indeterminados. | **[CONCLUÍDA - Commit `74d8c60`]** Fachada administrativa thread-safe, registro de host ativo e inspeção de lock da engine. |
| **4.5.2-F.2** | Failsafes, resiliência de concorrência e supervisão assíncrona (ACH-01 a ACH-05). | `core/routine_engine.py`<br>`core/routine_host.py`<br>`core/routine_scheduler.py` | Tarefas órfãs; cancelamentos não cooperativos; falso timeout. | **[CONCLUÍDA - Commits `f2d900f`, `7540b17`, `a99cd5b`, `8db851f`]** 154 testes integrados de rotinas aprovados; supervisão contínua. |
| **4.5.3** | Ferramenta `manage_routine` exposta ao modelo e integração com Gemini Live (Decisão D6). | `actions/routine_action.py`<br>`tests/test_routine_action.py`<br>`tests/test_action_loader.py` | Concorrência com `_execute_tool`; travamento do loop. | **[CONCLUÍDA]** 5 operações (`list`, `status`, `disable`, `enable`, `run`); portão HUD para enable; recusa de disparo real desabilitado; 27 testes dedicados em `test_routine_action.py`. |
| **4.5.4** | Interface no Dashboard Local (PWA/HTML) com toggles de controle e telemetria de status. | `dashboard/server.py`<br>`dashboard/static/app.html`<br>`tests/test_dashboard_routines.py` | Dessincronização de estado entre UI web e backend. | **[PRÓXIMA ETAPA PLANEJADA]** Toggle de ativação e disparo manual refletidos em tempo real na interface web e persistidos no disco. |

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
- **Risco:** Baixo (Reversível; organização de ambiente local).

### Exemplo 3: Encerramento do Dia
- **Gatilho:** Horário diário (23:00) ou voz ("encerrar o dia").
- **Passos:**
  1. `system_status` (coleta resumo final de métricas operacionais).
  2. `reminder` (agenda revisão matinal de tarefas pendentes).
- **Risco:** Baixo (Reversível).

---

## 11. Riscos e Questões em Aberto para Decisão

1. **Política de Despacho de Confirmação:** Se uma rotina agendada para horário em que o usuário está ausente solicitar uma ação irreversível, o portão de confirmação deve expirar por timeout com cancelamento silencioso ou emitir alerta sonoro no ambiente? *(Recomendação: timeout de 60s com cancelamento seguro e registro no log).*
2. **Persistência de Agendamento do SO vs. Motor Interno:** Devemos manter lembretes e alarmes simples delegados ao Task Scheduler do Windows (`actions/reminder.py`) e utilizar o motor interno exclusivamente para rotinas multi-passos, ou unificar tudo no motor interno? *(Recomendação: manter `reminder.py` independente para garantias do SO e usar o motor interno para as rotinas complexas).*
3. **Comportamento em Falha de Passo Intermediário:** Para passos não críticos (ex: consulta de clima offline), a rotina deve prosseguir com os passos seguintes ou abortar por completo? *(Recomendação: parâmetro declarativo `"on_error": "continue" | "abort"` definido por rotina e por passo).*
4. **Armazenamento de Rotinas:** Confirmar se `config/routines.json` permanece descompactado em texto plano para fácil inspeção do usuário ou se requer validação por hash/assinatura HMAC para impedir adulteração externa. *(Recomendação: JSON legível com validação rigorosa de JSON Schema no carregamento).*
5. **Impacto no Tempo de Boot:** Rotinas com gatilho `boot` devem aguardar um período de estabilização (ex: 15s) após o término da inicialização do Gemini Live para não competir por CPU e áudio com o briefing? *(Recomendação: atraso escalonado de segurança de 15 segundos).*

---

## 12. Decisões do Usuário (Etapa 4.1)

Com base na auditoria da Etapa 4.0, ficam homologadas as seguintes decisões diretivas (D1 a D7) para a implementação do núcleo do motor de rotinas na v1:

- **D1:** Ação que exija confirmação sem resposta em 60 s: cancelar com segurança, registrar na auditoria e sinalizar aviso silencioso (sem voz); nunca executar por timeout.
- **D2:** Lembretes simples continuam no Windows Task Scheduler (`actions/reminder.py`); o motor trata sequências de vários passos.
- **D3:** Por passo: `on_error` "abort" por padrão; "continue" só se declarado e apenas em passos de somente leitura.
- **D4:** JSON com validação de esquema estrita e verificação de integridade; divergência: quarentena (rotinas desabilitadas, log, reaprovação explícita do usuário).
- **D5:** Rotinas de boot aguardam atraso configurável (padrão 15 s) após a sessão Live conectar e nunca iniciam durante fala em curso ou ferramenta em voo.
- **D6:** Rotinas criadas ou editadas por voz nascem desabilitadas e só ativam após confirmação explícita do usuário.
- **D7:** Allowlist v1: `get_current_time`, `system_status`, `recall_memory`, `weather_report`, `web_search`, `flight_finder`, `window_manager`, `open_app`, `video_player`, `youtube_video`, `reminder`, `manage_monitor`, `save_memory`. Qualquer outra ferramenta é recusada na validação. `screen_process` e `close_camera` só com `allow_sensitive` e nunca em gatilhos automáticos.

---

## 13. RoutineScheduler (Etapa 4.2 — Fase A: Desenho Arquitetural)

### 13.1 Objetivo e Escopo
O `RoutineScheduler` é um componente autônomo e isolado encarregado de gerenciar o ciclo de vida temporal da execução periódica de rotinas declarativas, monitorando disparadores de relógio, boot e eventos temporais.
- **No Escopo da v1:**
  - Loop assíncrono supervisionado com intervalos configuráveis de verificação (padrão de 1.0 a 5.0 s), sem busy-wait.
  - Consumo exclusivo da API pública real do `RoutineEngine` (`tick`, `execute_routine`, `stop_all`, `resume_from_kill_switch`, `_kill_switch_active`, `_quarantine`, `notify_boot`).
  - Totalmente testável de forma determinística via injeção de relógio civil, relógio monotônico e função de sleep virtual (sem `time.sleep` ou esperas reais de parede).
  - Controle de concorrência estrito (execução estritamente sequencial, 1 rotina por vez, com fila limitada e descarte auditado).
  - Respeito integral ao estado de quarentena, ao kill switch de emergência e aos predicados de ocupação do host (`speech_in_progress`, `tool_in_flight`, `is_session_connected`).
- **Fora de Escopo da v1:**
  - Nenhuma alteração no código do `RoutineEngine` (`core/routine_engine.py`) nem em seus testes unitários (`tests/test_routine_engine.py`).
  - Nenhuma integração com o arquivo canônico [`main.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py) nesta etapa (agendador permanece isolado).
  - Nenhum acesso a rede real, microfone real ou Gemini Live em tempo real.
  - Não executa expressões cron arbitrárias com sintaxe não suportada pelo engine (apenas `boot`, `schedule` diário/dias e `interval`).

### 13.2 Arquivos a Criar na Fase B
1. `core/routine_scheduler.py`: Implementação da classe `RoutineScheduler`.
2. `tests/test_routine_scheduler.py`: Suíte de testes unitários determinísticos isolados.
*Confirmação:* Nenhum arquivo pré-existente será modificado na Fase B além do registro documental correspondente.

### 13.3 Auditoria da API Real do `RoutineEngine` e Mapeamento de Contratos
Com base na inspeção direta do código em [`core/routine_engine.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/routine_engine.py):

| Método / Propriedade no Código | Assinatura Real | Retorno Real | Exceções Lançadas | Efeitos Colaterais e I/O | Nota de Uso pelo Scheduler |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `tick` | `tick(self, now: Optional[datetime] = None) -> List[str]` | `List[str]` (IDs elegíveis) | Nenhuma (captura e audita erros de parse) | I/O síncrono em disco (`save_ledger` atômico via `os.replace` se houver disparo) | Avalia predicados e elegibilidade; marca status `"started"` no ledger |
| `execute_routine` | `async execute_routine(self, routine_id: str, dry_run: bool = False) -> Dict[str, Any]` | `Dict[str, Any]` (relatório de execução) | `RoutineQuarantineError` (se em quarentena) | Executa despachos de passos, adquire `_lock`, registra auditoria | Execução assíncrona com timeout por passo |
| `notify_boot` | `notify_boot(self) -> None` | `None` | Nenhuma | Atualiza `self._boot_time = self.clock()`, grava log de auditoria | Deve ser chamado pelo scheduler ou host quando o arranque ocorre |
| `stop_all` | `stop_all(self, reason: str = "kill_switch") -> None` | `None` | Nenhuma | Seta `_kill_switch_active = True`, ativa `_current_cancel_event` | Interrompe cooperativamente a rotina ativa e bloqueia novos disparos |
| `resume_from_kill_switch` | `resume_from_kill_switch(self) -> None` | `None` | Nenhuma | Seta `_kill_switch_active = False` | Reativa o motor para novos disparos |
| `_kill_switch_active` | Atributo booleano interno (`bool`) | `bool` | Nenhuma | Leitura direta de estado | Consulta rápida sem efeito colateral |
| `_quarantine` | Atributo booleano interno (`bool`) | `bool` | Nenhuma | Leitura direta de estado | Consulta rápida para bloqueio de agendamento |
| `clear_quarantine` | `clear_quarantine(self, user_approval=None) -> bool` | `bool` | `RoutineSecurityError` | Altera quarentena e registra auditoria | Exige aprovação explícita |
| `enable_routine` | `enable_routine(self, routine_id, user_approval=None) -> bool` | `bool` | `RoutineQuarantineError`, `RoutineSecurityError` | Grava rotinas em disco | Exige aprovação explícita |
| `load_ledger` / `save_ledger` | `load_ledger() -> None`, `save_ledger() -> None` | `None` | Nenhuma (tolerante) | I/O síncrono em disco (`memory/routines_ledger.json`) | Persistência atômica do ledger |

> [!WARNING]
> **Incompatibilidades de Nomenclatura Identificadas:**
> 1. `due_routines`: Não existe no engine; o método canônico é `tick(now)`.
> 2. `trigger_kill_switch` / `reset_kill_switch`: Não existem com esses nomes; os métodos reais são `stop_all(reason)` e `resume_from_kill_switch()`.
> 3. `is_killed` / `is_quarantined`: Propriedades públicas inexistem; acessam-se `_kill_switch_active` e `_quarantine`.
> 4. `circuit_breaker` / `get_ledger_history`: Não implementados no motor da v1.
> O `RoutineScheduler` operará estritamente sobre a API real sem forçar adições ao engine.

### 13.4 Semântica Temporal (Relógio Civil vs. Monotônico)
1. **Relógio Civil (`clock` / `datetime.now`):**
   - Utilizado exclusivamente para cálculo e casamento de horários agendados (`schedule` diário e semanal no fuso local UTC-3).
   - Sujeito a saltos de sincronização NTP e horário de verão. Para evitar duplicidades em retrocessos de relógio, o ledger atua como barreira definitiva de idempotência: a chave de slot incorpora a data e minuto (`YYYY-MM-DD_HH:MM`).
2. **Relógio Monotônico (`time.monotonic`):**
   - Utilizado para o cálculo de intervalos de tick (`interval`), timeouts de execução, adiamentos de ocupação e medição do atraso pós-boot (`boot_delay_seconds`).
   - Imune a alterações ou saltos de relógio de parede e imune a suspensão/hibernação com avanço contínuo.
3. **Tratamento de Disparos Perdidos (Missed Schedules):**
   - **Gatilhos Diários/Semanais (`schedule`):** Se a máquina estiver suspensa ou o JARVIS desligado no minuto exato do agendamento (ex: 08:00) e o sistema acordar às 08:15, o agendamento perdido **não é executado retroativamente**, evitando disparos intempestivos ou avalanche de tarefas passadas. O evento de perda é registrado em log de auditoria (`SCHEDULE_MISSED_DURING_DOWNTIME`).
   - **Gatilho de Boot (`boot`):** Executa uma única vez por ciclo de inicialização estável da aplicação, desde que cumprido o atraso pós-Live (15 s) e a sessão esteja conectada.
   - **Gatilho de Intervalo (`interval`):** O próximo disparo é reprogramado para `agora + intervalo`, sem compensação de intervalos omitidos.

### 13.5 Concorrência, Ciclo de Vida e Fila de Execução
1. **Ciclo de Vida do Scheduler:**
   - `start()`: Inicia a tarefa assíncrona do loop de agendamento em background (desligado por padrão, exige chamada explícita).
   - `stop()`: Interrompe graciosamente o loop principal; se houver rotina em execução, solicita cancelamento cooperativo e aguarda timeout de segurança (padrão 5.0 s).
   - `pause()`: Suspende a verificação e o despacho de novos ticks sem cancelar a rotina em andamento.
   - `resume()`: Restabelece o loop de verificação após pausa.
   - `shutdown()`: Encerramento final definitivo com cancelamento forçado seguro de todas as corrotinas gerenciadas.
2. **Fila e Limite de Concorrência:**
   - **Concorrência = 1:** O agendador garante que no máximo uma única rotina execute concorrentemente (`_running_task is None`).
   - **Fila de Disparos Elegíveis:** Capacidade limitada a 5 entradas (`asyncio.Queue(maxsize=5)`). Caso uma rotina longa atrase outros agendamentos e a fila atinja a capacidade máxima, os novos disparos são descartados com log de alerta (`QUEUE_OVERFLOW_DROP`), impedindo esgotamento de memória.
3. **Tratamento de Ocupação e Adiamento:**
   - O scheduler consulta os predicados `is_speech_in_progress()`, `is_tool_in_flight()` e `is_session_connected()`.
   - Se o host estiver ocupado no instante de um tick agendado, o disparo é **adiado cooperativamente** por um backoff curto (ex: 5 segundos) antes de descartar, reavaliando a ocupação sem busy-wait.

### 13.6 Isolamento de Falhas e Segurança
1. **Tolerância a Falhas:** Exceções levantadas durante a execução de uma rotina ou falha de despachante são capturadas pelo bloco de supervisão do scheduler. O loop do scheduler **nunca morre** e o processo host não é derrubado.
2. **Auditoria Mascarada:** Todo evento registrado pelo scheduler passa pela sanitização rigorosa de `mask_sensitive_data`, garantindo que parâmetros de ferramentas, tokens ou dados pessoais nunca vazem nos logs.
3. **Respeito ao Kill Switch e Quarentena:** Antes de qualquer invocação a `execute_routine`, o scheduler realiza verificação direta de `_kill_switch_active` e `_quarantine`. Havendo bloqueio ativo, a execução é rejeitada sumariamente.

### 13.7 Plano de Testes Virtuais Determinísticos (Fase B)
A suíte `tests/test_routine_scheduler.py` será 100% determinística através de injeção de dependências:
- Relógio civil simulado (`fake_clock`).
- Relógio monotônico simulado (`fake_monotonic`).
- Função assíncrona de sleep virtual (`fake_sleep`), que avança o tempo virtual instantaneamente sem bloquear o loop de eventos real.
- Cenários a cobrir:
  1. *Ciclo de vida:* start, stop limpo, pause, resume e shutdown.
  2. *Disparo pontual agendado:* execução correta no minuto exato e bloqueio de disparo duplicado no mesmo minuto via ledger.
  3. *Horários perdidos:* confirmação de não execução retroativa após salto temporal (suspensão simulada).
  4. *Adiamento por ocupação:* adiamento de disparo enquanto fala ou ferramenta estiverem ativas, seguido de execução limpa ao liberar.
  5. *Kill switch ativo:* parada imediata do despacho e bloqueio de novos disparos da fila.
  6. *Quarentena:* recusa de despacho enquanto o motor estiver em quarentena.
  7. *Isolamento de exceções:* simulação de crash no despachante sem afetar a continuidade do loop do agendador.
  8. *Fila cheia:* descarte seguro e auditado ao estourar capacidade máxima.

### 13.8 Critérios de Aceite da Fase B
1. Implementação estritamente isolada em `core/routine_scheduler.py` e `tests/test_routine_scheduler.py`.
2. 100% dos testes unitários novos aprovados sem qualquer dependência de rede, tempo de espera real ou áudio.
3. Zero modificações em `core/routine_engine.py`, `main.py` ou qualquer teste pré-existente.
4. Suíte completa passando integralmente (757 + novos testes unitários aprovados).

### 13.9 Decisões Normativas da Fase B (B1 a B10) e Auditoria Real
Homologação das decisões operacionais para a implementação isolada do RoutineScheduler:
- **B1 (Tick Síncrono no Loop):** O scheduler chama `engine.tick(now)` diretamente na thread do loop de eventos (sem `asyncio.to_thread`), pois o engine não é thread-safe; o `os.fsync` do ledger ocorre apenas no disparo efetivo.
- **B2 (Adiamento por Ocupação e Expiração):** Reutilização estrita da janela de elegibilidade do engine (`core/routine_engine.py:731-737`); expiração rastreada pelo scheduler de 120 s para horários e 300 s para boot com evento auditado `deferred_expired`.
- **B3 (Boot Condicionado):** Disparo de boot ocorre exclusivamente após a sessão Live estar conectada (`is_session_connected() == True`) e decorrido o atraso de 15 s; em modo offline não dispara e executa uma única vez por inicialização.
- **B4 (Fila e Concorrência Estrita):** Fila máxima de 5 disparos pendentes (`maxsize=5`); estouro gera descarte auditado com `queue_overflow_drop`; execução sequencial de 1 rotina por vez respeitando o lock do engine.
- **B5 (Desligado por Padrão):** O scheduler é instanciado desabilitado (`_enabled = False`); `start()` só inicia a execução após chamada explícita de habilitação pelo host (`enable()`).
- **B6 (Desfecho Terminal Auditado no Ledger):** Como o engine marca `"started"` no `tick()` e não expõe API pública para atualizar o ledger sem sobrescrever o arquivo diretamente, o scheduler não altera o engine e garante que todo ID retornado pelo `tick()` receba exatamente um desfecho terminal registrado em sua auditoria (`executed`, `failed`, `cancelled`, `dropped_overflow`, `deferred_expired`).
- **B7 (Kill Switch e Quarentena Vigiados):** Leitura de `_kill_switch_active` e `_quarantine` (ou `is_killed`/`is_quarantined`); se ativos, nenhum disparo ocorre; o scheduler nunca reverte quarentena nem kill switch por conta própria.
- **B8 (Ciclo de Vida Completo e Cancelamento Limpo):** Suporte a `start`, `stop`, `pause`, `resume` e `shutdown`; `shutdown` cancela cooperativamente a rotina em andamento com timeout de 5s sem deixar tasks órfãs, propagando `asyncio.CancelledError`.
- **B9 (Isolamento de Falhas e Auto-Pausa):** Exceções em tick ou execução são tratadas sem derrubar o loop nem o host; após 5 falhas consecutivas internas do scheduler, ele se auto-pausa e registra auditoria.
- **B10 (Idempotência e Disparos Perdidos):** Disparos perdidos durante paradas ou suspensões não são retroativos; saltos de relógio civis para frente ou para trás não provocam duplicidades nem laços infinitos.

---

## 14. Pré-requisitos antes da integração ao main.py (Checklist de Homologação)

Antes de qualquer integração futura do motor e do agendador ao loop canônico de [`main.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py), os seguintes 10 pré-requisitos técnicos e de segurança devem ser obrigatoriamente cumpridos e validados:

- [x] **1. Aprovação Estrita para Quarentena e Ativação:** **[CUMPRIDO NA ETAPA 4.3 FASE B]** Os métodos `clear_quarantine`, `enable_routine`, `aclear_quarantine` e `aenable_routine` recusam terminantemente booleanos estáticos soltos em tempo de execução com `RoutineSecurityError`, aceitando exclusivamente callables dinâmicos no momento da invocação ou `confirm_gate` real assíncrono. Booleanos literais só são admitidos através do parâmetro explícito `allow_bool_for_testing=True`, restrito a testes unitários e verificado por teste de contrato.
- [ ] **2. Despacho Vigiado por Portão e Allowlist:** O adaptador que conecta o `tool_dispatcher` do motor às ferramentas reais do JARVIS deve passar todas as chamadas sem exceção pela verificação estrita de `ALLOWLIST_V1` e pelo portão centralizado [`core/confirm.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/confirm.py), sem desvios ou bypasses diretos.
- [ ] **3. Proteção Contra Adulteração Externa de Arquivos:** Os caminhos `config/routines.json`, `config/routines.json.hash` e `memory/routines_ledger.json` devem ser explicitamente blindados contra modificação por ferramentas autônomas de manipulação de disco (`actions/file_controller.py`, `actions/dev_agent.py`, `actions/desktop.py` e controle de navegador) com bloqueio preventivo e auditoria de violação (Etapa 4.6).
- [ ] **4. Quarentena de Rotinas Criadas por Voz (D6):** Qualquer ferramenta de voz que cadastre ou altere rotinas deve obrigatoriamente invocar `register_routine(..., created_via_voice=True)`, garantindo que a rotina nasça desabilitada e exija confirmação humana independente posterior no HUD/voz para ativação.
- [ ] **5. Vinculação do Kill Switch aos Mecanismos de Emergência:** A tecla de atalho de emergência global ([`core/hotkey.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/hotkey.py)) e as intenções semânticas de interrupção por voz ([`core/semantic_intent.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/semantic_intent.py)) devem acionar imediatamente `engine.stop_all(reason="emergency_stop")` e `scheduler.pause()`.
- [ ] **6. Conexão Fiel dos Predicados de Ocupação:** Ligar os callables injetados no motor e agendador aos campos reais de telemetria do host: `is_speech_in_progress` -> `lambda: getattr(self, "_is_speaking", False) or getattr(self, "_streaming_audio", False)`, `is_tool_in_flight` -> `lambda: getattr(self, "_tool_in_flight", False)` e `is_session_connected` -> `lambda: self.session is not None`.
- [ ] **7. Política Default Off:** O motor e o agendador devem ser inicializados desativados por padrão (`enabled=False`), necessitando de configuração explícita em arquivo e habilitação supervisionada após a conexão estável da sessão Live.
- [ ] **8. Teste Real Homologado e Supervisionado:** Execução supervisionada de ponta a ponta em ambiente de teste real (sessão Live ativa, áudio conectado, verificação de não interferência em conversação) antes da liberação de qualquer rotina com disparo automático.
- [x] **9. Endurecimento das Propriedades de Estado no Engine (Item 1i):** **[CUMPRIDO NA ETAPA 4.3 FASE B]** Exposição de propriedades públicas somente leitura `@property is_killed(self) -> bool` e `@property is_quarantined(self) -> bool` no `RoutineEngine`. O `RoutineScheduler` foi migrado para utilizá-las estritamente, sem acessar atributos protegidos `_kill_switch_active` ou `_quarantine`, com comportamento fail-closed auditado via `engine_contract_violation`.
- [ ] **10. Blindagem de Acesso Direto a Arquivos de Rotina (Item 1j):** Restrição arquitetural no host impedindo que agentes executem rotinas sem passar pelo engine ou que alterem o ledger diretamente, garantindo a integridade HMAC-SHA256 e o isolamento de auditoria.

### 14.1 Limitações Estruturais e Pendências Futuras Mapeadas
1. **Limitação do Ledger do Engine (Status "started"):**
   - O `RoutineEngine` registra entradas com status `"started"` no ledger no instante exato do `tick()` para assegurar persistência atômica com `os.fsync` e prevenir disparos retroativos duplicados.
   - O motor não oferece método público para reabrir e sobrescrever entradas individuais do ledger com status final (`completed`, `failed`, `cancelled`).
   - Por projeto normativo da Etapa 4.2/4.3, o desfecho terminal de toda rotina é garantido e auditado de forma isolada e contínua pelo `RoutineScheduler` via eventos `ROUTINE_TERMINAL_OUTCOME` e descarte vigiado.
2. **Pendência Futura: Notificação por Voz Cooperativa ("announce"):**
   - O anúncio sonoro do resultado de uma rotina deve ocorrer estritamente quando o assistente estiver ocioso (`is_speech_in_progress == False`).
   - A fala deve ser desligável por padrão (`voice_notification: False` nas rotinas e passos) e desativável globalmente por configuração do usuário.
3. **Pendência Futura: Coordenação com o Briefing Nativo de Boot:**
   - O disparo de rotinas de boot com atraso de 15 segundos deve sincronizar-se com a reprodução matinal do `briefing_service.py` do JARVIS, garantindo que rotinas com fala não colidam com o áudio do briefing.

---

## 15. Integração ao main.py (Etapa 4.3 — Fase A: Planejamento Arquitetural)

### 15.1 Objetivo e Limites de Escopo
- **Objetivo:** Projetar detalhadamente a amarração supervisionada do `RoutineEngine` e `RoutineScheduler` no processo canônico [`main.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py) do assistente JARVIS Mark LV, garantindo não interferência com o ciclo Live do Gemini, isolamento de falhas, respeito estrito à concorrência e conformidade com o modelo de segurança do assistente.
- **Limites de Escopo na Fase A:** Estritamente planejamento e auditoria de código. Nenhuma alteração é feita em `main.py`, `core/routine_engine.py`, `core/routine_scheduler.py` ou qualquer outro arquivo de código-fonte nesta fase.

### 15.2 Arquitetura de Integração: Módulo Adaptador `core/routine_host.py`
Para manter o princípio da responsabilidade única e minimizar alterações em [`main.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py) (estimativa de **15 a 25 linhas adicionadas no arquivo principal**), toda a amarração operacional é encapsulada em um componente isolado: `core/routine_host.py`.

```
+-----------------------------------------------------------------------+
|                              main.py                                  |
|  - shutdown_event           - _is_speaking / _streaming_audio         |
|  - _on_emergency_stop       - _tool_in_flight                         |
|  - semantic_intent          - session (Live)                          |
+-----------------------------------+-----------------------------------+
                                    | instancia / injeta
                                    v
+-----------------------------------------------------------------------+
|                       core/routine_host.py                            |
|  - RoutineHostManager:                                                |
|      * Injeção de predicados e relógios                               |
|      * Inicialização condicional (config routines.enabled)             |
|      * Criação isolada de RoutineEngine e RoutineScheduler            |
|      * Adaptador de despacho vigiado (ALLOWLIST_V1 + confirm.py)       |
|      * Ponte de interrupção e paradas de emergência                   |
+-------------------+-------------------------------+-------------------+
                    |                               |
                    v                               v
+-----------------------------------+   +-------------------------------+
|     core/routine_engine.py        |   |    core/routine_scheduler.py |
| - Validação de integridade HMAC   |   | - Loop assíncrono supervision |
| - Execução passo a passo vigiada  |   | - Adiamento por ocupação      |
| - Ledger local append-only        |   | - Fila estrita maxsize=5      |
| - Circuit breaker e quarentena    |   | - Auto-pausa por falhas       |
+-----------------------------------+   +-------------------------------+
```

### 15.3 Auditoria das Estruturas Canônicas de `main.py`
A auditoria minuciosa da versão canônica de [`main.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py) estabeleceu as seguintes correspondências exatas de componentes:

| Item Auditado | Arquivo e Localização | Comportamento Real e Decisão de Integração |
| :--- | :--- | :--- |
| **1a. Ciclo de Vida e TaskGroup** | [`main.py:3477-3546`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L3477-L3546) | O `async with TaskGroup() as tg` em `JarvisLive.run` é efêmero e específico da sessão Gemini Live conectada. Desconexões voluntárias (GoAway a cada 9–15 min) e quedas cancelam e desenrolam esse TaskGroup. **Decisão:** O scheduler **NÃO** deve ser alocado dentro desse TaskGroup efêmero; deve ser gerenciado no escopo superior da aplicação (`JarvisLive` loop externo), sobrevivendo a reconexões enquanto o predicado `is_session_connected()` bloqueia execuções durante o intervalo desconectado. |
| **1b. Predicados de Ocupação** | [`main.py:798, 807, 958, 975, 2644, 3479`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L798) | - Fala: `lambda: getattr(self, "_is_speaking", False) or getattr(self, "_streaming_audio", False)`<br>- Ferramenta em voo: `lambda: getattr(self, "_tool_in_flight", False)`<br>- Sessão conectada: `lambda: getattr(self, "session", None) is not None`<br>- Modo offline: `not getattr(self, "_is_online", True)` |
| **1c. Despacho de Ferramentas** | [`main.py:1693-1885`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L1693-L1885) | `_execute_tool` manipula timeouts (`TOOL_TIMEOUTS`), cancelamento via `task_manager`, verificação de política offline e despacha para handlers registrados. **Decisão:** O adaptador de despacho reutiliza os handlers do `_action_registry` sem instanciar `types.FunctionResponse` e sem sintetizar fala de retorno ao modelo Live, isolando a saída na auditoria da rotina. |
| **1d. Portão de Confirmação** | [`core/confirm.py:83-116`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/confirm.py#L83-L116) | `request(action_name, description, run, undo, category, risk)` enfileira requisição para o HUD PyQt6 e aguarda resolução do operador. O adaptador do motor de rotinas invocará `request()` sempre que a ferramenta exigir confirmação ou for destrutiva. Em modo headless, se não houver callback de UI registrado, a requisição é negada por segurança. |
| **1e. Paradas de Emergência** | [`main.py:1374, 1400, 3398`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L1374) | - Atalho global ([`core/hotkey.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/hotkey.py)) invoca `self._on_emergency_stop()`.<br>- Intenção semântica de cancelamento por voz invoca `self.semantic_intent.classify()` com ação `stop`.<br>**Decisão:** Ambos os pontos invocarão `routine_host.emergency_stop()`, acionando `engine.stop_all(reason="emergency_stop")` e `scheduler.pause()`. |
| **1f. Encerramento Gracioso** | [`main.py:3426, 3556-3575`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L3426) | `self._shutdown_event` é acionado no encerramento da aplicação ou fechamento de janela. O shutdown ordenado chamará `await routine_host.shutdown(timeout=5.0)`. |
| **1g. Flag e Configurações** | [`memory/config_manager.py:27`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/memory/config_manager.py#L27) | `config/api_keys.json` ou `config/routines_config.json`. A flag `routines.enabled` será `False` por padrão. Arquivos de configuração de rotinas e ledger permanecerão fora de controle remoto via `.gitignore`. |
| **1h. Modo Offline e Headless** | [`main.py:975, 1460`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/main.py#L975) | Em modo offline (`_is_online=False`), ferramentas que dependem de rede são rejeitadas pelo engine (`evaluate_step_offline`). O boot de rotinas aguarda obrigatoriamente a sessão Live estar conectada, portanto não dispara offline. Em modo headless, qualquer confirmação de operador sem HUD falha por recusa preventiva. |
| **1i. Endurecimento do Engine** | [`core/routine_engine.py:340, 348`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/routine_engine.py#L340) | Adicionar propriedades `@property is_killed` e `@property is_quarantined`. Proibir booleanos literais em `clear_quarantine` e `enable_routine` em produção (aceitar apenas callable/portão com `allow_bool_for_testing=True` para suíte de testes). |
| **1j. Blindagem de Escrita** | [`actions/file_controller.py:100`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/actions/file_controller.py#L100) | Impedir que chamadas a ferramentas de arquivo alterem `config/routines.json`, `config/routines.json.hash` ou `memory/routines_ledger.json`. |

### 15.4 Ciclo de Vida e Ordem de Inicialização e Encerramento
1. **Instanciação (Boot de `JarvisLive.__init__`):**
   - Leitura de `config/routines_config.json` ou `config_manager`. Se `routines.enabled == False`, o subsistema permanece inativo (`RoutineHostManager` em modo bypass).
   - Se habilitado, instancia `RoutineEngine` com `clock` canônico e `ALLOWLIST_V1`.
   - Instancia `RoutineScheduler` injetando `engine` e os predicados de ocupação do `JarvisLive`.
2. **Ativação da Aplicação (`JarvisLive.run`):**
   - No loop principal de aplicação, antes de entrar na conexão Live: inicializa a task do `scheduler` via `asyncio.create_task(scheduler.run())`.
   - Quando a sessão Live conecta (`is_session_connected() == True`), o scheduler detecta o estado e, após o atraso de boot de 15 segundos, processa o evento de boot.
3. **Resiliência a Quedas e Reconexões (GoAway):**
   - Quando o `TaskGroup` da sessão Live é finalizado para reconexão voluntária ou transitória, o `scheduler.run()` continua ativo no loop de eventos.
   - Como `self.session` torna-se `None`, `is_session_connected()` retorna `False`, impedindo qualquer disparo enquanto a reconexão estiver em progresso.
   - Assim que o novo `TaskGroup` estabelece uma nova sessão, `is_session_connected()` retorna `True` e o agendamento retoma sem saltos ou disparos perdidos executados indevidamente.
4. **Encerramento Gracioso (`shutdown_jarvis` / fechamento do HUD):**
   - `self._shutdown_event.set()` é sinalizado.
   - O host invoca `await routine_host.shutdown(timeout=5.0)`.
   - `scheduler.shutdown()` cancela cooperativamente rotinas em voo, espera até 5 s e desativa a task do loop.

### 15.5 Plano de Execução das Etapas e Evolução do Roadmap

```mermaid
flowchart TD
    A["Etapa 4.3 Fase B<br/>Endurecimento do Engine e Scheduler<br/>[CONCLUÍDA - 227197d]"] --> B["Etapa 4.4<br/>RoutineHostManager e main.py<br/>[CONCLUÍDA - 3301c9e]"]
    B --> C["Etapa 4.5.1<br/>Proteção Canônica de Arquivos<br/>[CONCLUÍDA - a0de7c6]"]
    C --> D["Etapa 4.5.2<br/>Fachada Administrativa no Host<br/>[CONCLUÍDA - 74d8c60]"]
    D --> E["Etapa 4.5.2-F.2<br/>Hardening de Failsafes (ACH-01 a ACH-05)<br/>[CONCLUÍDA - 8db851f]"]
    E --> F["Etapa 4.5.3<br/>Ferramenta manage_routine (D6)<br/>[CONCLUÍDA]"]
    F --> G["Etapa 4.5.4<br/>Interface no Dashboard Local (PWA)<br/>[PRÓXIMA ETAPA PLANEJADA]"]
    G --> H["Etapa 4.7<br/>Homologação e Teste Real Supervisionado<br/>[PLANEJADA]"]
```

1. **Etapa 4.3 — Fase B (Endurecimento do Engine e Scheduler) [CONCLUÍDA - Commit `227197d`]:**
   - Implementação das propriedades públicas `@property is_killed` e `@property is_quarantined` em `RoutineEngine`.
   - Modificação de `clear_quarantine` e `enable_routine` para exigir `confirm_gate` ou callable em produção, recusando `bool` solto a menos que `allow_bool_for_testing=True` seja passado explicitamente.
   - Atualização e expansão de `tests/test_routine_engine.py` e `tests/test_routine_scheduler.py` cobrindo o novo contrato.
2. **Etapa 4.4 (Criação de `core/routine_host.py` e Amarração em `main.py`) [CONCLUÍDA - Commits `e4eb37d` / `3301c9e`]:**
   - Criação do componente `RoutineHostManager` em `core/routine_host.py`.
   - Amarração cirúrgica em `main.py` (39 linhas adicionadas), com flag `routines.enabled` desligada por padrão.
   - Suíte `tests/test_main_routine_wiring.py` (6 testes) validando todo o ciclo de vida e emergência.
3. **Etapa 4.5.1 (Proteção Canônica de Arquivos de Rotinas) [CONCLUÍDA - Commit `a0de7c6`]:**
   - Salvaguarda canônica contra mutação externa dos arquivos `config/routines.json*`, `config/routines_config.json` e `memory/routines_ledger.json`.
   - Interceptação defensiva em `actions/file_controller.py`, `actions/code_helper.py` e `actions/file_processor.py` (43 testes em `test_routine_file_protection.py`).
4. **Etapa 4.5.2 (Fachada Administrativa no Host) [CONCLUÍDA - Commit `74d8c60`]:**
   - Métodos públicos administrativos thread-safe, registro de host ativo e timeout determinístico com inspeção técnica de lock.
5. **Etapa 4.5.2-F.2 (Hardening de Failsafes e Tolerância Assíncrona) [CONCLUÍDA - Commits `f2d900f`, `7540b17`, `a99cd5b`, `8db851f`]:**
   - Resolução completa dos achados de integridade e concorrência ACH-01 a ACH-05 com supervisão contínua de tarefas não cooperativas e timeout global delimitador.
6. **Etapa 4.5.3 (Ferramenta `manage_routine` no Gemini Live — Decisão D6) [CONCLUÍDA]:**
   - Implementação de `actions/routine_action.py` cobrindo 5 operações canônicas (`list`, `status`, `disable`, `enable`, `run`) e 27 testes dedicados em `tests/test_routine_action.py`.
   - Validação estrita de argumentos e consumo desacoplado da fachada administrativa do `RoutineHostManager`.
   - Habilitação subordinada obrigatoriamente a portão físico de confirmação no HUD via `core.confirm.request`.
   - Execução manual de rotinas desabilitadas restrita exclusivamente ao modo de simulação (`dry_run=True`), com recusa preventiva de disparos reais.
7. **Etapa 4.5.4 (Integração no Dashboard Local PWA/HTML) [PRÓXIMA ETAPA PLANEJADA]:**
   - Card dedicado no Dashboard web para controle operacional, visualização de logs e disparo manual.
8. **Etapa 4.7 (Homologação e Teste Real Supervisionado) [PLANEJADA]:**
   - Execução do protocolo com operador presente, ativando `routines.enabled=True`, validando disparos pontuais, adiamento em fala e resposta ao atalho de emergência.

### 15.6 Protocolo de Teste Real Supervisionado (Checklist Pré-Liberação)
- [ ] **T1. Partida com Flag Desligada:** Verificar que com `routines.enabled=False` o JARVIS inicia normalmente sem instanciar tasks de rotinas.
- [ ] **T2. Boot Supervisionado com Sessão Conectada:** Com flag ativada e rotina de boot cadastrada (somente leitura), verificar que o boot só dispara 15 s após a sessão Live estar conectada.
- [ ] **T3. Não Interferência na Conversação:** Iniciar fala contínua com o JARVIS no instante do tick de uma rotina; verificar no log que o scheduler adia o disparo (`is_speech_in_progress == True`).
- [ ] **T4. Validação de Concorrência:** Garantir que nenhuma rotina execute enquanto uma ferramenta Live estiver em execução pelo usuário (`_tool_in_flight == True`).
- [ ] **T5. Teste do Atalho de Emergência:** Disparar uma rotina de passos múltiplos e pressionar a tecla de parada de emergência global; verificar parada imediata no motor e pausa no agendador.
- [ ] **T6. Teste de Sobrevivência a GoAway:** Forçar reconnect da sessão Live do Gemini; verificar que o loop do scheduler não é derrubado e retoma normalmente na nova sessão.

### 15.7 Plano de Reversão e Riscos
- **Risco 1: Conflito de Concorrência no Despacho de Ferramentas:**
  - *Mitigação:* O adaptador consulta `_tool_in_flight` antes de despachar e aciona um lock cooperativo durante a execução do passo.
- **Risco 2: Latência no Loop do Scheduler:**
  - *Mitigação:* Nenhuma chamada I/O síncrona ou de rede é feita na thread do loop; o fsync do ledger é delegado ou protegido por timeout.
- **Plano de Reversão Imediato:**
  - Em caso de qualquer comportamento imprevisto em produção, a flag `routines.enabled` em `config/routines_config.json` ou `config/api_keys.json` é alternada para `False`, neutralizando completamente o subsistema de rotinas sem necessidade de rebuild ou reinstalação do software.

---

## 16. Adaptador RoutineHostManager (Etapa 4.4 — Parte A: Implementação Isolada)

### 16.1 Decisões Normativas da Parte A (C1 a C8)
- **C1 (Flag e Falha Segura):** A ativação do motor depende exclusivamente do arquivo dedicado `config/routines_config.json` com campo booleano `{"enabled": true}`. Arquivo ausente, ilegível, malformado ou com tipo não booleano é interpretado estritamente como desabilitado (`False`). Nenhuma variável de ambiente ou leitura de `config/api_keys.json` é admitida.
- **C2 (Zero Efeito quando Desabilitado):** Com `enabled=false`, nenhuma task assíncrona é instanciada, nenhum arquivo de rotinas ou ledger é lido ou gravado no disco, nenhum despachante é chamado. Métodos de ciclo de vida (`start()`, `shutdown()`) operam como no-ops seguros e idempotentes.
- **C3 (Hospedagem e Notificações de Sessão):** O host é construído fora do `TaskGroup` efêmero da sessão Gemini Live. Ele expõe métodos de notificação `notify_session_connected()` e `notify_session_lost()` e monitora os predicados do processo (`is_speech_in_progress`, `is_tool_in_flight`, `is_session_connected`, `is_online`).
- **C4 (Despacho com Defesa em Profundidade):** O despachante do host valida a ferramenta contra a allowlist estrita `ALLOWLIST_V1` antes de invocar o executor injetado. Exceções operacionais do executor são encapsuladas e convertidas em respostas de falha (`{"status": "failed", "error": ...}`) sem propagar crash para o host. O cancelamento assíncrono é preservado e dados sensíveis são mascarados nos logs.
- **C5 (Confirmação Assíncrona Vigiada):** O host expõe `confirm_gate` assíncrono para o motor reutilizando a função de confirmação injetada (correspondente a `core/confirm.py`). Em modo headless (sem callback de confirmação) ou em caso de timeout/recusa, o gate nega preventivamente a execução.
- **C6 (Parada de Emergência e Retomada Estrita):** `emergency_stop()` cancela rotinas em andamento chamando `engine.stop_all(reason=...)` e pausa o agendador via `scheduler.pause()`. A retomada só é permitida através de `resume_after_emergency(user_approval=...)`, exigindo validação prévia por callable ou confirmação interativa com recusa estrita de booleanos soltos.
- **C7 (Isolamento de Saída Conversacional):** A execução de rotinas é registrada exclusivamente no ledger e na auditoria. Nenhuma síntese de voz, áudio ou injeção de texto é enviada para a conversa do modelo nesta etapa (recurso reservado para futura especificação de "announce").
- **C8 (API Pública do Host):** Interface limpa contendo: `start()`, `shutdown(timeout)`, `notify_session_connected()`, `notify_session_lost()`, `emergency_stop()`, `resume_after_emergency()`, propriedade somente leitura `status` e fábrica estática `create_from_config(config_path, ...)`.

### 16.2 Auditoria de Segurança dos Métodos de Modificação de Estado do Engine
Todos os métodos públicos do `RoutineEngine` foram auditados quanto à exigência de autorização:
- `clear_quarantine` / `lift_quarantine_with_approval`: Exigem callable dinâmico ou flag explícita `allow_bool_for_testing=True`, recusando booleanos soltos em produção com `RoutineSecurityError`.
- `aclear_quarantine`: Versão assíncrona exigindo callable, `confirm_gate` ou flag de teste.
- `enable_routine`: Exige callable dinâmico ou flag explícita, recusando booleanos soltos em produção com `RoutineSecurityError`.
- `aenable_routine`: Versão assíncrona exigindo callable, `confirm_gate` ou flag de teste.
- `register_routine`: Se criada por voz (`created_via_voice=True`), nasce forçosamente desabilitada; não levanta quarentena nem kill switch.
- `save_routines`: Apenas persiste definições e hash SHA256; não altera estado de travamento.
- `resume_from_kill_switch`: Operação de liberação do kill switch que agora é encapsulada e protegida no host por `resume_after_emergency(user_approval=...)`.

---

## 17. Ligação Mínima do RoutineHostManager ao main.py (Etapa 4.4 — Parte B)

### 17.1 Decisões Normativas da Parte B (E1 a E6)
- **E1 (Amarração Mínima e Orçamento de Linhas):** A integração em `main.py` foi realizada com exatamente 39 linhas adicionadas (teto estipulado de 40) e zero remoções de código existente. Um método despachante centralizado `_routine_hook(method, *a, **k)` padronizou as chamadas, protegendo todos os ciclos do hospedeiro contra exceções e ausência de configuração.
- **E2 (Import Tardio e Custo Zero no Boot):** O módulo `core.routine_host` é importado tardiamente apenas se o arquivo `config/routines_config.json` existir no disco. Com a flag ausente ou desabilitada, o impacto medido na inicialização de `JarvisLive` é de aproximadamente 0.09 ms (limite estipulado era 30 ms), garantindo custo zero e isolamento total.
- **E3 (Despacho Seguro e Não-Concorrente de Ferramentas):** O método `_execute_routine_tool` em `main.py` delega a chamada para `_action_registry.run` ou métodos auxiliares locais em thread worker assíncrona (`asyncio.to_thread`), sem alterar a flag `_tool_in_flight` (preservando o rastreamento exclusivo das ferramentas disparadas pelo Gemini Live), sem gerar objetos `FunctionResponse` para a sessão Live, e provendo um contexto de execução com callback `speak` seguro (no-op) para impedir emissão inadvertida de áudio/fala durante as rotinas.
- **E4 (Isolamento de Falhas e Tolerância nos Ciclos Live):** Todas as chamadas para o host (`start`, `notify_session_connected`, `notify_session_lost`, `emergency_stop`, `shutdown`) são isoladas com blocos `try/except Exception` que emitem apenas `logger.warning`, assegurando que nenhuma falha no subsistema de rotinas possa interromper o loop de áudio, as tarefas em segundo plano ou a reconexão automática do Gemini Live.
- **E5 (Amarração aos Canais de Parada de Emergência):** O host foi conectado diretamente aos dois pontos de parada emergencial de `main.py`:
  - Detecção de comando local de parada por voz (`_on_local_stop_detected` -> `self._routine_hook("emergency_stop", reason="voice_stop")`).
  - Acionamento do atalho global de teclado (`_on_emergency_stop` -> `self._routine_hook("emergency_stop", reason="emergency_hotkey_stop")`).
- **E6 (Contrato Estrito de Retomada):** A assinatura e docstring de `resume_after_emergency` em `core/routine_host.py` foram restritas para aceitar estritamente `Optional[Callable[[], bool]]`, vedando o uso de valores booleanos estáticos em ambiente de execução.

### 17.2 Evidência do Diff Cirúrgico em main.py
O diff exato adicionou 39 linhas e removeu 0 linhas, distribuídas cirurgicamente:
1. **No construtor `__init__`:** Inicialização opcional via `self.routine_host = self._init_routine_host()`.
2. **Despachante e inicializador seguro:** Métodos auxiliares `_routine_hook`, `_init_routine_host` e `_execute_routine_tool`.
3. **Em `_on_local_stop_detected`:** Gancho de parada de emergência por voz.
4. **Em `_on_emergency_stop`:** Gancho de parada de emergência por atalho global (Ctrl+Shift+X).
5. **Em `run`:**
   - Gancho de inicialização do host (`self._routine_hook("start")`).
   - Notificação de conexão da sessão Gemini Live (`self._routine_hook("notify_session_connected")`).
   - Notificação de encerramento/perda de sessão (`self._routine_hook("notify_session_lost")`).
   - Shutdown gracioso do host ao final do método `run` (`await self.routine_host.shutdown(timeout=5.0)`).

### 17.3 Suíte de Testes da Ligação
A suíte `tests/test_main_routine_wiring.py` (6 testes) valida de forma abrangente:
- Partida do JARVIS com flag ausente/desabilitada resultando em `routine_host is None`.
- Tolerância a falhas na inicialização do host.
- Disparo e isolamento de erros em todos os ganchos do ciclo de vida e emergência.
- Despacho seguro de ferramentas (`_execute_routine_tool`) sem tocar em `_tool_in_flight` e com no-op em `speak`.
- Análise estática da AST garantindo ausência de chamadas proibidas (`eval`, `exec`, `subprocess`, `os.system`).
- Respeito rigoroso ao teto de linhas adicionadas em `main.py` (máximo 40).

### 17.4 Protocolo de Teste Real Supervisionado (Etapa 4.4)
1. **Cenário 1 (Padrão de Fábrica — Flag Ausente):**
   - Executar `main.py` normalmente.
   - Verificar nos logs que o subsistema de rotinas não emite mensagens nem consome recursos.
   - Verificar que o atalho Ctrl+Shift+X continua respondendo normalmente.
2. **Cenário 2 (Flag Ativada Controlada):**
   - Criar temporariamente `config/routines_config.json` com `{"enabled": true}` e uma rotina inócua de teste.
   - Iniciar o assistente e confirmar no console o log de inicialização do `RoutineHostManager`.
   - Conectar a sessão Live e observar o disparo da rotina após os 15 s de boot delay.
   - Acionar o atalho de emergência e confirmar a interrupção da rotina no log sem afetar a estabilidade do JARVIS.
   - Remover o arquivo de configuração ao término do teste para restabelecer o modo desligado padrão.

---

## 18. Proteção Canônica de Arquivos de Rotinas (Etapa 4.5.1 — Commit `a0de7c6`)

### 18.1 Escopo e Salvaguardas de Integridade
A Etapa 4.5.1 estabeleceu a proteção canônica dos arquivos de configuração, definições e ledger do subsistema de rotinas contra alterações externas inadvertidas ou não autorizadas por ferramentas de sistema de arquivos:
- `config/routines.json` (definições de rotinas)
- `config/routines.json.sha256` (hash de integridade)
- `config/routines_config.json` (ativação do subsistema)
- `memory/routines_ledger.json` (ledger de auditoria e idempotência)

### 18.2 Interceptação Defensiva Canônica
Foram aplicadas travas canônicas em três módulos despachantes com operações no sistema de arquivos:
1. `actions/file_controller.py`: bloqueio em `create_file`, `write_file`, `delete_file`, `delete_folder`, `move_file`, `copy_file` e `rename_file`.
2. `actions/code_helper.py`: bloqueio em operações de gravação e manipulação de código (`save_file`, `create_file`, `explain_action`).
3. `actions/file_processor.py`: bloqueio na extração de arquivos compactados contra sobreescrita direta ou via symlinks/path traversal.

A verificação (`is_protected_routine_path`) aplica:
- Normalização de caminhos relativos e absolutos com resolução canônica de caminho (`Path.resolve()`).
- Prevenção contra *path traversal* (`..`) e desvios de separadores (`/` e `\`).
- Tratamento nativo de *case-insensitivity* em ambientes Windows.
- Fail-closed: qualquer exceção durante a verificação de caminho é tratada como tentativa bloqueada com log de segurança.

A suíte `tests/test_routine_file_protection.py` (43 testes coletados) valida exaustivamente todas as operações, caminhos e variações de traversal.

---

## 19. Fachada Administrativa no RoutineHostManager (Etapa 4.5.2 — Commit `74d8c60`)

### 19.1 Métodos Públicos da Fachada Administrativa
Para permitir que futuros agentes, interfaces (voz / dashboard) e ferramentas controlem as rotinas de forma segura, a Etapa 4.5.2 expôs uma API administrativa thread-safe encapsulada em `core/routine_host.py`:
- `list_routines() -> List[Dict[str, Any]]`: snapshot isolado por cópia profunda (`copy.deepcopy`) sob lock administrativo (`_admin_lock`). Fail-safe: retorna `[]` se desativado ou sem motor.
- `get_routine(routine_id: str) -> Optional[Dict[str, Any]]`: consulta pontual isolada.
- `enable_routine(routine_id: str, user_approval: Any = None) -> Dict[str, Any]`: habilitação segura exigindo aprovação prévia via callable dinâmico ou `confirm_gate`, com fail-safe na persistência.
- `disable_routine(routine_id: str, user_approval: Any = None) -> Dict[str, Any]`: desativação segura protegida por `_admin_lock`.
- `clear_quarantine(user_approval: Any = None) -> Dict[str, Any]`: levantamento vigiado de quarentena.
- `execute_routine_manual(routine_id: str, dry_run: bool = False, timeout: Optional[float] = None) -> Dict[str, Any]`: disparo manual direto com isolamento estrito de timeout e fila prioritária.

### 19.2 Registro Global da Instância Ativa
Funções de módulo thread-safe em `core/routine_host.py`:
- `register_active_host(host: RoutineHostManager) -> None`
- `get_active_host() -> Optional[RoutineHostManager]`
- `unregister_active_host(host: RoutineHostManager) -> None`

Esse registro viabiliza o consumo da instância ativa do host por ferramentas desacopladas (como `manage_routine` no Gemini Live ou endpoints do dashboard) sem criar acoplamento circular nem quebrar o modelo de injeção de dependências.

### 19.3 Timeout Determinístico e Inspeção de Lock
O método estático `_is_task_waiting_on_engine_lock(task, lock)` inspeciona a fila de espera do `asyncio.Lock` da engine:
- Permite diferenciar timeouts ocorridos durante a contenção de lock de timeouts ocorridos durante a execução real de passos.
- Evita mutações desnecessárias de estado caso a tarefa tenha expirado antes de obter posse do lock da engine.

---

## 20. Hardening de Failsafes e Tolerância Assíncrona (Série 4.5.2-F.2)

A série F.2 (resolução e blindagem dos achados ACH-01 a ACH-05) consolidou a resiliência assíncrona do motor, do host e do agendador:

### 20.1 ACH-01 e ACH-04: Invariantes do Engine e Falhas do Despachante (Commit `f2d900f`)
- **ACH-01 (RoutineEngine):** Limpeza no `finally` de `execute_routine` restrita estritamente a `self._current_cancel_event is local_cancel_event`. Impede que o término de uma corotina limpe o evento de cancelamento pertencente a outra corotina concorrente. Cancelamentos externos propagam `asyncio.CancelledError` limpando as invariantes sem corrupção de estado.
- **ACH-04 (RoutineEngine & Host):** Reconhecimento formal de saídas de despachante que retornam dicionários operacionais com `{"status": "failed", "error": ...}`. O motor trata o retorno como falha real do passo, loga `STEP_ERROR` e respeita a política `on_error` declarativa do passo ou da rotina (`abort` vs `continue`).

### 20.2 ACH-02: Cancelamento Delimitado e Supervisão Contínua no Host (Commit `7540b17`)
- **Janela Delimitada (`cancel_timeout_seconds=2.0`):** Cancelamentos em `execute_routine_manual` aguardam até o limite configurado antes de liberar a execução do chamador.
- **Supervisão Contínua de Tarefas Desobedientes:** Tarefas que ignoram o cancelamento não são abandonadas como órfãs; são retidas em `_pending_cancelled_tasks` com callback `_on_late_task_done` para observar conclusão ou exceções tardias.
- **Serialização de Despacho:** O predicado `_has_active_tasks()` verifica tarefas em execução e pendentes em supervisão, prevenindo que uma nova rotina tente adquirir o lock da engine enquanto corotinas anteriores ainda estiverem ativas em background.

### 20.3 ACH-05-A, ACH-05-C e ACH-05-D: Ciclo de Vida do Scheduler (Commit `a99cd5b`)
- **ACH-05-A (Encerramento Bounded no Shutdown):** `RoutineScheduler.shutdown()` concede janela delimitada (`shutdown_timeout_seconds` + `cancel_timeout_seconds`). Tarefas que não terminarem são movidas para `_supervise_pending_task()`.
- **ACH-05-C (Preservação da Fila no Stop):** `RoutineScheduler.stop()` cancela sob supervisão a tarefa ativa em voo, mas preserva intactos os itens enfileirados em `_queue` sem emitir descartes indevidos.
- **ACH-05-D (Observação de Exceções Tardias):** O callback `_on_late_task_done` no scheduler captura e registra exceções tardias em tarefas canceladas (`SCHEDULER_LATE_EXCEPTION` e `ROUTINE_TERMINAL_OUTCOME`), prevenindo avisos de *unhandled task exception*.
- **Serialização de Despacho no Agendador:** O loop `_run_loop()` verifica `not self._has_active_tasks()` antes de despachar o próximo item da fila, bloqueando novos despachos enquanto corotinas anteriores canceladas permanecerem ativas em supervisão.
- **Idempotência:** Chamadas sucessivas a `stop()` e `shutdown()` são idempotentes e operam como no-ops seguros se o agendador já estiver no estado de destino.

### 20.4 ACH-05-B: Timeout Global de Rotinas Agendadas (Commit `8db851f`)
- **Parâmetro `routine_timeout_seconds: Optional[float] = None`:**
  - Padrão `None` preserva integralmente o caminho de execução direta anterior.
  - Validação defensiva rigorosa: rejeita tipos não numéricos, booleanos (`True`/`False`), valores `<= 0`, `NaN` e `inf` com `ValueError`.
- **Delimitação Temporal Supervisionada:**
  - Despacho assíncrono delimitado via `asyncio.wait({routine_task}, timeout=self.routine_timeout_seconds)`.
  - Checagem defensiva de conclusão na borda temporal exata antes de solicitar o cancelamento forçado.
  - Cancelamento direcionado: dispara `routine_task.cancel()` apenas na rotina específica, sem acionar `engine.stop_all()`.
  - Transferência de tarefas não cooperativas para supervisão contínua caso excedam `cancel_timeout_seconds`.
- **Auditoria e Desfecho Terminal:**
  - Emissão de `SCHEDULER_ROUTINE_TIMEOUT`.
  - Registro terminal `ROUTINE_TERMINAL_OUTCOME` com `status="failed"` e `event="routine_execution_timeout"`.
- **Política de Falhas Consecutivas e Auto-Pausa:**
  - Remoção do reset indevido de `_consecutive_failures` que ocorria a cada ciclo do tick de `_run_loop()`.
  - O contador agora é incrementado em falhas de rotina, timeouts e erros de tick, sendo zerado estritamente em execuções concluídas com sucesso (`terminal_status="executed"`) ou em comandos de retomada/início (`resume()` / `start()`).
  - Auto-pausa acionada ao atingir `consecutive_failure_threshold` (default: 5).
- **Encerramento Concorrente (Fechamento da Lacuna M-01):**
  - Validação comprovada de que a invocação de `shutdown()` concorrentemente a uma rotina com timeout global ativo cancela a tarefa, aciona `stop_all` do motor, não produz falsos timeouts, limpa tarefas e encerra o sistema cooperativamente sem desfechos terminais duplicados.

---

## 21. Consolidação da Suíte Integrada e Histórico de Validação

### 21.1 Registro da Suíte de Testes Integrada (183 testes)
A validação cruzada do subsistema de rotinas registrou aprovação na suíte combinada expandida de 183 testes unitários e de integração (validação da Etapa 4.5.3):
- `tests/test_routine_engine.py`: 35 testes coletados
- `tests/test_routine_file_protection.py`: 43 testes coletados
- `tests/test_routine_host.py`: 37 testes coletados
- `tests/test_routine_scheduler.py`: 33 testes coletados
- `tests/test_main_routine_wiring.py`: 6 testes coletados
- `tests/test_routine_action.py`: 27 testes coletados (Etapa 4.5.3)
- `tests/test_action_loader.py`: 2 testes coletados (19 ferramentas ativas)
- **Total:** 183 passed, 2 warnings (avisos pré-existentes de depreciação de terceiros em `google.genai.types` e `pynvml`).

*Nota metodológica:* Esses números refletem a contagem de testes coletados por módulo e a aprovação registrada na execução em ambiente de homologação, constituindo evidência técnica comprovada daquela validação, não garantia universal de ausência de falhas em cenários não cobertos.

---

## 22. Arquitetura e Contrato da Ferramenta `manage_routine` (Etapa 4.5.3 / Decisão D6)

### 22.1 Finalidade e Mecanismo de Descoberta
A ferramenta `manage_routine` (`actions/routine_action.py`) expõe ao modelo multimodal Gemini Live o controle conversacional e a consulta do subsistema de rotinas automatizadas do JARVIS. A ferramenta é descoberta dinamicamente pelo `core/action_loader.py` através do dicionário exportado `TOOL`, integrando-se ao catálogo do modelo sem edição invasiva em `main.py`.

### 22.2 As Cinco Operações Autorizadas
A ferramenta é estritamente restrita a 5 ações canônicas via parâmetro `action`:
1. **`list`:** Apresenta lista concisa e formatada para fala com todas as rotinas cadastradas (nome, ID, estado ativa/inativa e tipo de gatilho).
2. **`status`:**
   - *Sem `routine_id`:* Reporta o estado operacional global imutável do subsistema (estado do scheduler, contagem de rotinas ativas, status de quarentena e parada de emergência).
   - *Com `routine_id`:* Localiza a rotina específica e reporta nome, estado, tipo de gatilho, quantidade de passos e eventuais alertas de quarentena ou emergência.
3. **`disable`:** Desabilita imediatamente a rotina indicada persistindo `enabled=False` em disco sob `_admin_lock` do host. Não requer confirmação humana (ação defensiva imediata).
4. **`enable`:** Submete a ativação da rotina ao portão humano físico de confirmação no HUD. A rotina só é persistida como ativa após aprovação física explícita.
5. **`run`:** Solicita execução manual com timeout determinístico de 20 segundos e ausência de retentativas automáticas pós-timeout (sem garantia de idempotência caso haja novo disparo manual após desfecho indeterminado).

### 22.3 Validação Rigorosa de Argumentos e Identificadores
- **Parâmetros Inesperados:** Qualquer parâmetro fora de `{"action", "routine_id", "dry_run"}` é sumariamente recusado com `[ERRO]`.
- **Tipagem Estrita de `dry_run`:** Requer `isinstance(val, bool)`. Strings (`"true"`, `"false"`) ou números inteiros são estritamente rejeitados sem coerção implícita.
- **Tipagem de `routine_id`:** Exige string não vazia. Invocações das operações `run`, `enable` e `disable` sem `routine_id` são bloqueadas antes de atingir o host.
- **Consumo Desacoplado da Fachada:** `manage_routine` interage unicamente através de `get_active_host()` e dos métodos públicos de `RoutineHostManager`, preservando o encapsulamento estrito das estruturas internas (`_lock`, `_routines`, `_kill_switch_active`). Se o host for `None` ou `enabled=False`, a ferramenta retorna mensagem amigável sem lançar exceções.

### 22.4 Segurança da Operação `enable` e Dependência da Interface Gráfica
- **Portão Humano Obrigatório no HUD:** O modelo de IA não tem permissão para ativar rotinas diretamente por parâmetro. A operação `enable` invoca `core.confirm.request(...)`, condicionando a ativação à confirmação por banner com botões CONFIRM / CANCEL na interface gráfica (HUD).
- **Callback Fechado:** A ativação real via `host.enable_routine(routine_id, user_approval=lambda: True)` ocorre exclusivamente dentro do callback disparado por `confirm.resolve(accepted=True)` quando o usuário clica fisicamente no HUD.
- **Prevenção de Empilhamento e Caducidade:** Se já houver confirmação pendente (`confirm.pending_title()`), a solicitação é recusada. O banner expira irreversivelmente após 90 segundos (`TIMEOUT_SECONDS = 90.0`), descartando o callback.
- **Dependência do HUD (Headless):** Se a interface gráfica não estiver conectada (`_show_cb is None`), a solicitação é recusada defensivamente, garantindo que o sistema nunca ative rotinas às cegas.
- **Bloqueio em Quarentena e Emergência:** Habilitações são terminantemente bloqueadas se `st.is_quarantined` ou `st.is_killed` estiverem ativos.

### 22.5 Política de Execução e Garantias de Simulação (`dry_run`)
- **Rotinas Desabilitadas:**
  - *Com `dry_run=False` (Disparo Real):* A execução é **recusada** preventivamente com `[RECUSADO]`, impedindo acionamentos operacionais de rotinas inativas via voz.
  - *Com `dry_run=True` (Simulação):* A execução é **permitida**, viabilizando testes de integridade e validação sem efeitos externos.
- **Garantias de `dry_run`:** Em modo de simulação, o motor valida os passos e parâmetros, mas **omite completamente o despacho a ferramentas externas** (`self.tool_dispatcher`), retornando `status="dry_run_success"`.
- **Limitações de `dry_run`:** A simulação comprova a validade estrutural da rotina e dos parâmetros declarados, mas não valida a disponibilidade em tempo real de serviços de rede de terceiros ou dispositivos periféricos.

### 22.6 Limitações de Timeout, Estado Indeterminado e Tarefas em Andamento
- **Timeout Determinístico de 20s:** O disparo manual aplica timeout estrito de 20 segundos via `execute_routine_manual_threadsafe`, inferior ao timeout padrão de 25s de `main.py`.
- **Classificação Conservadora:** Se ocorrer timeout, o host diferencia se a rotina estava suspensa aguardando o lock (`WAITING_LOCK`), em despacho (`DISPATCHING`) ou em estado desconhecido (`UNKNOWN`).
- **Estado Indeterminado:** Se o timeout ocorrer durante o despacho de passos, a ferramenta reporta expressamente `Estado: execução subjacente incerta` e o status de cancelamento (`pendente` ou `concluído`), não garantindo que ferramentas externas já acionadas tenham sido interrompidas.
- **Diferença entre Desabilitar e Interromper:** A operação `disable` apenas altera a flag da rotina para o futuro; ela **não cancela retroativamente** tarefas que já estejam em voo no momento da desativação. A resposta ao modelo explicita essa ressalva.
- **Ausência de Retentativas Automáticas e Limites de Idempotência:** Timeouts não disparam retentativas automáticas pelo sistema, prevenindo duplicações autônomas. Contudo, não há garantia absoluta de idempotência se o usuário ou o modelo solicitar uma nova execução manual após um timeout classificado como incerto/indeterminado, visto que ferramentas externas já acionadas podem ter produzido efeitos colaterais.

---

## 23. Próxima Etapa Planejada: Etapa 4.5.4 (Interface no Dashboard Local PWA/HTML)
Com a fachada administrativa consolidada e a ferramenta `manage_routine` integrada ao Gemini Live, o roadmap avança para a interface gráfica de controle:
- **Card de Rotinas no Dashboard Local:** Exibição em tempo real de rotinas cadastradas, toggles de ativação/desativação e botão de disparo manual.
- **Telemetria e Logs:** Visualização das últimas execuções a partir do ledger em `memory/routines_ledger.json`.
