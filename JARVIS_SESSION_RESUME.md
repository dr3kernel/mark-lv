# JARVIS MARK LV — REGISTRO DE CONTINUIDADE DE SESSÃO (RESUME)

**Data de Registro:** 24 de Outubro de 2026
**Status do Projeto:** Estável, Auditado e Homologado com Etapas 2 e 3 Concluídas (GoAway, except*, backoff limpo no __init__)
**Última Etapa Concluída:** **Etapa 3 — Inicialização de `_conn_backoff` no `__init__`, Remoção de `hasattr` e Correção do RESUME**
**Próxima Etapa Planejada:** **Etapa 4 — Auditoria e Investigação Controlada das Quedas 1008 sem GoAway**
**Ambiente:** Python 3.14.8 (`C:\Users\andre\mark-lv-dev-venv\Scripts\python.exe`) no Windows 11 Pro for Workstations (Build 26200)
**Hardware do Host:** AMD Ryzen 7 5700U (8 núcleos físicos, 16 threads lógicas), 18,73 GB RAM total  
**Repositório:** `C:\Users\andre\Desktop\Mark-LV-main\Mark-LV-main`  

---

## 1. Ambiente e Base Git

- **Repositório:** `C:\Users\andre\Desktop\Mark-LV-main\Mark-LV-main`
- **Branch / Base Git:** `etapa-3-backoff-init` (consolidada via fast-forward em `main`)
- **Arquivos Não Rastreados Preservados:** `screenshot.png` (mantido intacto no working tree, fora do rastreamento do Git)
- **Tags de Referência Criadas:**
  - `backup-main-pre-merge` (`bbd168fb2b757b8b33d0390d5e87edf84b9b9c4a`): ponto de restauração de `main` anterior aos merges.
  - `etapa-2-goaway-validada` (`286f6986d3b7495033c202d05e85d6243488c1c4`): commit funcional e de testes homologados da Etapa 2.
  - `etapa-2-resume` (`5e506a3bb9ce1fc5c53f3c8f72a499b104781b00`): primeiro commit documental do RESUME.
  - `etapa-2-resume-r2` (`6edc33f4db39e86f85beef27d4ce114d542cc710`): revisão documental com verificação de tempos e contagens.
  - `etapa-3-backoff-init-ok`: tag de conclusão da Etapa 3.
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
  - Ajuste estrito em `JarvisLive._calculate_backoff` implementando a regra dependente de `hasattr(self, "_conn_backoff")`: na primeira falha de uma execução sob instância sem o atributo, o backoff dobra a partir de `init_backoff` (4s sob padrão 2s); caso `_conn_backoff <= 0` (após reset), retorna `init_backoff` (2s); em utilitário isolado sem o atributo, retorna `init_backoff` (compatível com `test_session_utils.py` e `test_connectivity_homologation.py`).
  - Resultado: **732 testes aprovados, 0 falhas, 0 erros (100% da suíte)**.
- **Etapa 2.7 — Teste Operacional Real de GoAway (Sessão de 15m11s):**
  - Execução operacional real em ambiente de produção (16:50:06 às 17:05:17).
  - Às 17:03:33, recebimento do sinal GoAway com `time_left=50.0s`: decorridos 13m27s desde o boot da aplicação e ~9m01s de conexão contínua da sessão 2 (iniciada às 16:54:32).
  - Às 17:03:57, execução graciosa de `request_reconnect(keep_context=True, reason="server GoAway")`: encerramento voluntário limpo (`category=voluntary_reconnect`, `close_code=None`, duração total de 564.53s na sessão 2), reconexão imediata com `backoff=0s` e `resumed=sim`.
  - Zero interrupções perceptíveis e ausência total de `policy_abort`.
- **Etapa 2.8 — Auditoria das Quedas 1008:**
  - Investigação de 61 eventos históricos de `policy_abort` nos logs divididos por tipo de mensagem:
    - 0 de 61 ocorreram durante fala (`speech_in_progress=False`) ou durante execução de ferramenta (`tool_in_progress=False`).
    - **(i) Quedas cuja mensagem de erro continha GoAway (28 ocorrências):** 21 na faixa de 580 a 620 s, 5 em <200 s e 2 na faixa de 200 a 400 s (duração mín 153.2s, mediana 590.8s, máx 610.9s). Todas continham no traceback `Connection aborted because the client failed to close the connection after receiving a GoAway signal once the session durat`, sendo tratadas diretamente pela Etapa 2 via reconexão voluntária antecipada. Como 7 dessas quedas com GoAway ocorreram em sessões menores que 400 s (5 delas em ~153 s), comprova-se que o grupo de ~153 s não é exclusivamente atribuível a inatividade.
    - **(ii) Quedas sem GoAway na mensagem (33 ocorrências):** 23 na faixa <200 s, 6 em 200 a 400 s e 4 em 400 a 580 s (duração mín 151.2s, mediana 153.3s, máx 528.6s). Ocorreram sem aviso de GoAway e sem causa confirmada pelo servidor, sendo recuperadas com reconexão imediata em ~2 s; a hipótese técnica de "timeout de inatividade do canal" aplica-se exclusivamente a estas 33 quedas sem GoAway no texto, permanecendo como hipótese investigativa ao lado de "reciclagem de nós do servidor".
    - **(iii) Quedas sem mensagem localizável:** 0 ocorrências (todas as 61 quedas foram plenamente localizadas e categorizadas no log).
- **Etapa 2.9 — Merge Fast-Forward para `main`:**
  - Consolidação direta via `git merge --ff-only` de `fix/goaway-on-canonical` em `main`.
  - Suíte completa reexecutada em `main`: **732 passed, 0 failed, 0 errors**.
- **Etapa 3 — Inicialização de `_conn_backoff` no `__init__` e Remoção de `hasattr`:**
  - Inicialização explícita de `self._conn_backoff = 0` no `__init__` da classe `JarvisLive` (ao lado de `_initial_conn_backoff` e `_max_conn_backoff`).
  - Remoção completa de `hasattr(self, "_conn_backoff")` em `_calculate_backoff`; preservação de `prev = getattr(self, "_conn_backoff", 0)` estritamente por segurança em objetos instanciados via `__new__`.
  - Semântica de backoff unificada e determinística:
    - `voluntary_reconnect`: retorna 0s.
    - Sessões estáveis (`dur >= 60.0`): retorna `init_backoff` (2s ou padrão 3s).
    - Categorias `network` e `other`: na primeira falha (`prev <= 0`), retorna `min(init_backoff, ceiling)` (2s); falhas subsequentes dobram progressivamente (`min(max(init_backoff, prev) * 2, ceiling)`: 4s, 8s, 16s).
    - Demais categorias: preservado o comportamento anterior.
  - Ajuste estrito de teste em `test_scenario_e2_backoff_progression_and_recovery` ([`tests/test_connectivity_homologation.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_homologation.py)) para refletir a sequência real de falhas a partir do estado inicial: `2 -> 4 -> 8 -> 16`.
  - Suíte completa: **732 passed, 0 failed, 0 errors em 389.75s (100% de aprovação)**.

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

1. **Reconexão Voluntária sob GoAway:** Ao receber `go_away` com `time_left`, o JARVIS programa a reconexão voluntária antecipada (`request_reconnect(keep_context=True, reason="server GoAway")`), garantindo troca de canal sem `policy_abort` e com `backoff=0s`.
2. **Tratamento Estruturado de Concorrência via `except*`:** Em Python 3.11+, o bloco `run()` desempacota `ExceptionGroup` via `except*`, capturando exceções assíncronas isoladas sem mascarar falhas fatais.
3. **Cálculo Determinístico de Backoff Exponencial (Sem `hasattr`):** `self._conn_backoff` é inicializado como `0` no `__init__`. Na primeira falha (`prev <= 0`), retorna `min(init_backoff, ceiling)` (2s sob configuração padrão); em falhas consecutivas rápidas, dobra progressivamente (4s, 8s, 16s). Desconexões voluntárias retornam `0s`, sessões estáveis (`dur >= 60.0s`) retornam `init_backoff`, e `getattr(self, "_conn_backoff", 0)` existe exclusivamente por segurança para objetos instanciados via `__new__`.
4. **Decisão Semântica Centralizada:** Governança total por [`core/semantic_intent.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/core/semantic_intent.py) para distinguir corte de fala, cancelamento e confirmação.
5. **Microfone Persistente e VAD:** Captura unificada e `silence_duration_s = 0.50` mantidos.
6. **Despacho COM/SAPI5 Não-Bloqueante:** Worker persistente com cancelamento rápido em < 1 ms via `SVSFPurgeBeforeSpeak`.
7. **Gate de Áudio durante Tool Call Mantido em Aberto sem Evidência de Causalidade:** Como 0 de 61 quedas analisadas ocorreram durante execução de ferramenta, o portão de silenciamento em `_listen_audio` permanece como pendência investigativa, exigindo verificação prévia sobre o impacto na captação da fala humana e no barge-in antes de qualquer alteração de código.

---

## 5. Resultados Empíricos de Testes

Execução completa em `main` via `python -m pytest -q --continue-on-collection-errors`:

| Suíte / Domínio | Abrangência | Resultado |
| :--- | :--- | :--- |
| **GoAway & Reconexão Supervisionada** | [`tests/test_goaway_reconnect.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_goaway_reconnect.py) | **6 passed** (100%) |
| **Homologação e Resiliência de Conectividade** | [`tests/test_connectivity_homologation.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_homologation.py), [`tests/test_connectivity_resilience.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_resilience.py), [`tests/test_connectivity_voice_safety.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_connectivity_voice_safety.py) | **51 passed** (100%) |
| **Interrupção Semântica e Decisão de Voz** | [`tests/test_semantic_interruption.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_semantic_interruption.py) | **60 passed** (100%) |
| **Worker SAPI5 Persistente e Áudio** | [`tests/test_persistent_sapi5_worker.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_persistent_sapi5_worker.py), [`tests/test_audio_stream_recovery.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_audio_stream_recovery.py), [`tests/test_audio_viseme_sync.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_audio_viseme_sync.py), [`tests/test_viseme_sync_and_interrupt.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_viseme_sync_and_interrupt.py) | **28 passed** (100%) |
| **Otimização de Inicialização e VAD** | [`tests/test_startup_optimization_g1_g2.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_startup_optimization_g1_g2.py), [`tests/test_whisper_warmup_telemetry.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_whisper_warmup_telemetry.py), [`tests/test_vad_latency_homologation.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_vad_latency_homologation.py) | **24 passed** (100%) |
| **Segurança, Memória Atômica e Sandbox** | [`tests/test_crypto_store.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_crypto_store.py), [`tests/test_memory_atomic.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_memory_atomic.py), [`tests/test_forget_gate.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_forget_gate.py), [`tests/test_exec_guard.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_exec_guard.py), [`tests/test_browser_cancel_recovery.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_browser_cancel_recovery.py), [`tests/test_confirm_external.py`](file:///C:/Users/andre/Desktop/Mark-LV-main/Mark-LV-main/tests/test_confirm_external.py) | **52 passed** (100%) |
| **Demais Módulos do Repositório (Offline, UI, Dashboard, Actions)** | Restante dos arquivos de teste da suíte (43 arquivos) | **511 passed** (100%) |
| **TOTAL GERAL DA SUÍTE** | `pytest -q --continue-on-collection-errors` (soma dos grupos: 6 + 51 + 60 + 28 + 24 + 52 + 511 = 732) | **732 passed, 0 failed, 0 errors in 389.75s (100% de aprovação)** |

---

## 6. Pendências Técnicas e Próximos Passos (Etapa 4)

Com a consolidação da Etapa 3 (inicialização de `_conn_backoff` e 732 testes aprovados), ficam registradas as seguintes pendências técnicas:

1. **Gate de Áudio durante Execução de Ferramentas (`_tool_in_flight` gate em `_listen_audio`):**
   - Interromper a transmissão de frames de áudio enquanto chamadas de ferramentas estiverem pendentes; registrado como risco arquitetural latente sem evidência de causalidade nas quedas observadas (0 de 61 com ferramenta ativa). Avaliar somente com evidência empírica, medindo previamente o impacto na fala do usuário e no barge-in.
2. **Quedas 1008 sem GoAway (~150 a 300 s):**
   - Investigar a hipótese de timeout por inatividade do servidor quando o canal fica ocioso (aplicável exclusivamente às 33 quedas sem GoAway); avaliar keep-alive/ping proativo somente após teste controlado comparativo (sessão silenciosa de ~15 min versus fala a cada 60 s, comparando as durações observadas).
3. **Teste Real Prolongado em Regime Físico:**
   - Realizar sessão operacional estendida com voz humana no microfone, validando em regime contínuo o barge-in acústico/semântico, a sustentação da conexão e a resposta com ferramentas de longa duração.
4. **Ajuste de Timeout e Cancelamento Cooperativo em Ferramentas Externas:**
   - Padronizar cancelamento cooperativo com timeouts previsíveis em ações que executam automação de navegador ou requisições externas.
5. **Hardening de Reconexão sob Rede Degradada:**
   - Ampliar tolerância a oscilações intermitentes na camada de transporte com validação de aperto de mão TLS.
