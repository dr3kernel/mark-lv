# JARVIS MARK LV — REGISTRO DE CONTINUIDADE DE SESSÃO (RESUME)

**Data de Registro:** 24 de Outubro de 2026  
**Status do Projeto:** Estável, Auditado e Homologado com Etapa 2 Consolidada (GoAway, except* no run e backoff exponencial)  
**Última Etapa Concluída:** **Etapa 2.9 — Consolidação em main (Merge Fast-Forward) e Atualização do RESUME**  
**Próxima Etapa Planejada:** **Etapa 3 — Resiliência Operacional e Gate de Ferramentas em Voo (`_tool_in_flight`)**  
**Ambiente:** Python 3.14.8 (`C:\Users\andre\mark-lv-dev-venv\Scripts\python.exe`) no Windows 11 Pro for Workstations (Build 26200)  
**Hardware do Host:** AMD Ryzen 7 5700U (8 núcleos físicos, 16 threads lógicas), 18,73 GB RAM total  
**Repositório:** `C:\Users\andre\Desktop\Mark-LV-main\Mark-LV-main`  

---

## 1. Ambiente e Base Git

- **Repositório:** `C:\Users\andre\Desktop\Mark-LV-main\Mark-LV-main`
- **Branch / Base Git:** `main` (após fast-forward dos commits da Etapa 2: `4bb3515`, `8e375bf`, `286f698`)
- **Tags de Referência Criadas:**
  - `backup-main-pre-merge` (`bbd168fb2b757b8b33d0390d5e87edf84b9b9c4a`): ponto de restauração de `main` anterior ao merge.
  - `etapa-2-goaway-validada` (`286f6986d3b7495033c202d05e85d6243488c1c4`): commit funcional e de testes homologados com 732 testes aprovados.
  - `etapa-2-resume`: commit documental atualizando este RESUME.
- **Branches de Resguardo Mantidas:**
  - `backup/pre-goaway` (`bbd168f`): preservada intacta.
  - `fix/goaway-reconnect` (`249faa9`): histórico do porte inicial pré-canônico preservado.
- **Interpretador Python Homologado:** Python 3.14.8 (`C:\Users\andre\mark-lv-dev-venv\Scripts\python.exe`)
- **Processos Ativos:** Nenhum processo de teste, compilação ou execução em background ativo.

---

## 2. Histórico das Etapas Recentes e Consolidação da Etapa 2

### 2.1 Marcos Anteriores (2D.5.6A a 2D.5.9A)
- **Etapa 2D.5.6A — Auditoria de Latência e Desempenho Operacional:**
  - Identificou cold-start do Whisper (16,4s), travamento de telemetria `_turn_t0_speech_end`, VAD silence duration e overhead COM/SAPI5.
- **Etapa 2D.5.6B — Pré-Aquecimento do Whisper e Telemetria de Voz:**
  - Reduziu a 1ª transcrição offline de 16,4s para 203ms (warmup escalonado).
- **Etapa 2D.5.6C — Homologação de Latência e Desempenho Operacional do VAD:**
  - Fixação fundamentada de `silence_duration_s = 0.50` para evitar cortes prematuros em pausas naturais (300–420 ms).
- **Etapa 2D.5.6D — Implementação do Worker SAPI5 Persistente:**
  - Despacho COM não-bloqueante em 0,011 ms e barge-in imediato em < 1 ms via `SVSFPurgeBeforeSpeak`.
- **Etapa 2D.5.7A a 2D.5.7C — Otimizações Estruturais de Inicialização (G1 a G5):**
  - Lazy imports estruturados (`_LazyModule`), desduplicação do microfone em `ClapDetector` e redução de pico de CPU de ~840% para 527%.
- **Etapa 2D.5.8A — Interrupção Semântica por Voz:**
  - Módulo [`core/semantic_intent.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/semantic_intent.py) governando decisões de corte de fala e cancelamento sem falsos positivos.
- **Etapa 2D.5.9A — Auditoria Integrada de Desempenho e Estabilidade:**
  - Identificação de regressões pontuais sanadas e mapeamento da necessidade do tratamento de GoAway e reconexão supervisionada.

### 2.2 Ciclo Completo da Etapa 2 (GoAway, Reconexão, Canônico e Consolidação)
- **Etapa 2.0 — Diagnóstico e Arquitetura GoAway:**
  - Mapeamento das mensagens `LiveServerMessage.go_away` (`time_left`) do Gemini Live. Implementação de reconexão graciosa voluntária antes da queda forçada pelo servidor.
- **Etapas 2.1 a 2.3 — Auditoria de Divergência de Baseline:**
  - Identificação de 45 falhas aparentes ao testar sobre uma baseline intermediária desatualizada em `fix/goaway-reconnect`. Worktrees comparativos comprovaram que as 45 falhas pertenciam à ausência de módulos canônicos recentes, e não a defeitos da Etapa 2.
- **Etapa 2.4 — Localização do `main.py` Canônico:**
  - Localização da versão de referência canônica da Etapa 2D.5.9A em `C:\Users\andre\Desktop\Mark-LV-main.zip` (SHA-256: `f9f651154417bbdc2bbf0bb698d360d784a6169211dd32e138b8aadd83f3e30b`).
- **Etapa 2.5 — Integração Canônica e Porte Limpo:**
  - Criação da branch `fix/goaway-on-canonical` a partir da base histórica estável.
  - Porte cirúrgico das funcionalidades da Etapa 2: detecção de `go_away` com agendamento de reconexão voluntária, substituição de `except Exception:` por `except*` com desempacotamento de `ExceptionGroup` em `run()`, e preservação da estrutura completa.
- **Etapa 2.6 — Resolução do Conflito de Backoff e Homologação 100%:**
  - Ajuste estrito em `JarvisLive._calculate_backoff` respeitando simultaneamente `test_session_utils.py` (cálculo isolado) e `test_connectivity_homologation.py` (instância com estado `_conn_backoff`).
  - Resultado: **732 testes aprovados, 0 falhas, 0 erros (100% da suíte)**.
- **Etapa 2.7 — Teste Operacional Real de GoAway (Sessão de 15m11s):**
  - Execução operacional real em ambiente de produção (16:50:06 às 17:05:17).
  - Às 17:03:33 (após 13m27s de conexão), recebimento do sinal GoAway com `time_left=50.0s`.
  - Às 17:03:57, execução graciosa de `request_reconnect(reason="server_goaway")`: encerramento voluntário limpo (`category=voluntary_reconnect`, `close_code=None`), reconexão imediata com `backoff=0s` e `resumed=sim`.
  - Zero interrupções perceptíveis e ausência total de `policy_abort`.
- **Etapa 2.8 — Auditoria Estatística das 61 Quedas 1008 Sem GoAway:**
  - Investigação de 61 eventos de `policy_abort` históricos nos logs:
    - 0 de 61 ocorreram durante fala (`speech_in_progress=False`) ou durante execução de ferramenta (`tool_in_progress=False`).
    - 42,6% concentradas em ~153s (timeout de inatividade do gateway quando não há áudio/texto trafegado).
    - 34,4% concentradas em ~590–610s (limite máximo de 10 minutos de conexão por WebSocket no gateway Google).
    - Identificação de risco arquitetural latente: envio contínuo de áudio de ruído de fundo durante a execução de ferramentas lentas por falta de gate `_tool_in_flight` em `_listen_audio`.
- **Etapa 2.9 — Merge Fast-Forward para `main`:**
  - Consolidação direta via `git merge --ff-only` de `fix/goaway-on-canonical` em `main`.
  - Suíte completa reexecutada em `main`: **732 passed, 0 failed, 0 errors**.

---

## 3. Hashes e Conferência de Integridade de Arquivos

Para auditoria forense e garantia de rastreabilidade de ponta a ponta:

| Arquivo / Referência | Localização / Condição | SHA-256 |
| :--- | :--- | :--- |
| `main.py` canônico original | `C:\Users\andre\Desktop\Mark-LV-main.zip` | `f9f651154417bbdc2bbf0bb698d360d784a6169211dd32e138b8aadd83f3e30b` |
| `main.py` final consolidado | Bruto (CRLF) | `642daedf0a961e1614198c37584f5b2dc7410ceed4107912287dd85d4b3031e3` |
| `main.py` final consolidado | Normalizado (LF) / Repositório Git | `af9da685c157f78807475bf8797ef44c7189cb81f53d4b02950bab608e44aa10` |

---

## 4. Decisões Técnicas Preservadas

1. **Reconexão Voluntária sob GoAway:** Ao receber `go_away` com `time_left`, o JARVIS programa a reconexão voluntária antecipada (`request_reconnect(reason="server_goaway")`), garantindo troca de canal sem `policy_abort` e com `backoff=0s`.
2. **Tratamento Estruturado de Concorrência via `except*`:** Em Python 3.11+, o bloco `run()` desempacota `ExceptionGroup` via `except*`, capturando exceções assíncronas isoladas sem mascarar falhas fatais.
3. **Cálculo Híbrido de Backoff Exponencial:** `_calculate_backoff` aplica progressão exponencial com jitter em desconexões forçadas e garante backoff zerado em reinicializações voluntárias ou de teste isolado sem histórico prévio.
4. **Decisão Semântica Centralizada:** Governança total por [`core/semantic_intent.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/semantic_intent.py) para distinguir corte de fala, cancelamento e confirmação.
5. **Microfone Persistente e VAD:** Captura unificada e `silence_duration_s = 0.50` mantidos.
6. **Despacho COM/SAPI5 Não-Bloqueante:** Worker persistente com cancelamento rápido em < 1 ms via `SVSFPurgeBeforeSpeak`.

---

## 5. Resultados Empíricos de Testes

Execução completa em `main` via `python -m pytest -q --continue-on-collection-errors`:

| Suíte / Domínio | Abrangência | Resultado |
| :--- | :--- | :--- |
| **GoAway & Reconexão Supervisionada** | [`tests/test_goaway_reconnect.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_goaway_reconnect.py) | **13 passed** (100%) |
| **Homologação e Resiliência de Conectividade** | [`tests/test_connectivity_homologation.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_homologation.py), [`tests/test_connectivity_resilience.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_resilience.py), [`tests/test_connectivity_voice_safety.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_voice_safety.py) | **41 passed** (100%) |
| **Interrupção Semântica e Decisão de Voz** | [`tests/test_semantic_interruption.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_semantic_interruption.py) | **60 passed** (100%) |
| **Worker SAPI5 Persistente e Áudio** | [`tests/test_persistent_sapi5_worker.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_persistent_sapi5_worker.py), [`tests/test_audio_stream_recovery.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_audio_stream_recovery.py), [`tests/test_audio_viseme_sync.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_audio_viseme_sync.py), [`tests/test_viseme_sync_and_interrupt.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_viseme_sync_and_interrupt.py) | **47 passed** (100%) |
| **Otimização de Inicialização e VAD** | [`tests/test_startup_optimization_g1_g2.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_startup_optimization_g1_g2.py), [`tests/test_whisper_warmup_telemetry.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_whisper_warmup_telemetry.py), [`tests/test_vad_latency_homologation.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_vad_latency_homologation.py) | **24 passed** (100%) |
| **Segurança, Memória Atômica e Sandbox** | [`tests/test_crypto_store.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_crypto_store.py), [`tests/test_memory_atomic.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_memory_atomic.py), [`tests/test_forget_gate.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_forget_gate.py), [`tests/test_exec_guard.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_exec_guard.py), [`tests/test_browser_cancel_recovery.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_browser_cancel_recovery.py), [`tests/test_confirm_external.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_confirm_external.py) | **95 passed** (100%) |
| **Demais Módulos do Repositório (Offline, UI, Dashboard, Actions)** | Restante dos 58 arquivos de testes da suíte | **452 passed** (100%) |
| **TOTAL GERAL DA SUÍTE** | `pytest -q --continue-on-collection-errors` | **732 passed, 0 failed, 0 errors in 283.27s (100% de aprovação)** |

---

## 6. Pendências Técnicas e Próximos Passos (Etapa 3)

Com a estabilização completa da Etapa 2 e a suíte com 100% de aprovação, ficam registradas as seguintes pendências técnicas priorizadas para a Etapa 3:

1. **Implementação de Portão de Microfone durante Execução de Ferramentas (`_tool_in_flight` gate em `_listen_audio`):**
   - Evitar que fragmentos de áudio e ruído ambiente capturados durante chamadas de ferramentas longas continuem sendo transmitidos ao Gemini Live, prevenindo abortos remotos por timeout de contexto ou dessincronização de turnos.
2. **Monitoramento e Tratamento Específico do Limite de 10 Minutos (~590–610s):**
   - Investigar se desconexões que ocorrem na faixa de 10 minutos (limite de conexão do gateway Google) podem ser antecipadas por timer proativo mesmo na ausência de sinal explícito de `go_away`, diferenciando-as dos timeouts de inatividade (~150s).
3. **Ajuste de Timeout e Resiliência em Ferramentas Externas:**
   - Garantir cancelamento cooperativo com timeouts previsíveis em ferramentas que realizam automação de navegador ou requisições de rede.
4. **Hardening de Reconexão sob Degradação Severa de Rede:**
   - Ampliar tolerância a oscilações intermitentes com validação de handshake TLS e supressão de falsos alarmes de conectividade.
5. **Teste Operacional com Ferramentas de Longa Duração:**
   - Executar validação física com fluxo complexo de ferramentas ativas sob fala concorrente.
