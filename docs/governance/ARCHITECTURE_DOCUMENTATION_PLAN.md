# Mark-LV — Plano de documentação arquitetural

## Regra de ouro

Documentar o comportamento **real** encontrado no código, com referência
aos arquivos que o implementam. Arquitetura proposta vive em seção
separada, rotulada como proposta, e nunca é descrita como se já existisse.
Enquanto o AGY recupera o código-fonte, esta frente não escreve os
documentos finais de arquitetura — ela prepara o mapa e a ordem, para
documentar sobre o código já estabilizado, sem retrabalho nem conflito.

## Estado atual do código (base para o mapa)

Inventário verificado em 2026-12-21 sobre `main@22e53ce`:
178 arquivos rastreados, 150 Python (~63.910 linhas incluindo testes),
67 arquivos de teste. Pontos de entrada: `main.py` (3.850 linhas),
`headless.py`, `setup.py`; `ui.py` (6.068 linhas) concentra a interface.
Áreas: `core/` (47 arquivos), `actions/` (23), `dashboard/` (9),
`memory/` (3), `plugins/` (2), `config/` (4), `scripts/` (5),
`docs/` (2: rotinas e guia mobile).

## Estrutura alvo: `docs/architecture/`

| Documento | Fontes reais a documentar (verificar no código estabilizado) | Perguntas que deve responder |
|---|---|---|
| `SYSTEM_OVERVIEW.md` | `main.py`, `headless.py`, `ui.py`, `core/action_loader.py`, `core/plugin_loader.py` | Como o processo sobe, quais são os modos (GUI/headless), onde cada responsabilidade mora |
| `AUDIO_PIPELINE.md` | `core/audio_devices.py`, `core/wake_word.py`, `core/clap_detector.py`, `core/stop_detector.py`, `core/echo.py`, filas em `main.py` | Captura, VAD/interrupção, tamanhos e limites de filas, quem produz/consome cada fila |
| `STT_ARCHITECTURE.md` | `core/stt.py`, `core/offline_stt.py`, `core/offline_speech_accumulator.py`, `core/offline_intent_router.py` | STT online × offline, ciclo de vida das instâncias, fallback e quando cada um é dono do microfone |
| `LLM_ORCHESTRATION.md` | `core/gemini.py`, `core/llm_client.py`, `core/prompt.txt`, `core/prompt_safety.py`, `core/semantic_intent.py` | Montagem do prompt, orçamento de tokens por turno, tratamento de erro 503/backoff, roteamento de intenção |
| `TTS_ARCHITECTURE.md` | `core/tts.py`, `core/persistent_sapi5_worker.py`, `core/viseme.py` | Provedores de voz, ordem de fallback, sincronização de visemas; registrar onde o Fish Audio `s3-pro-free` realmente vive quando localizado (ausente no commit-base) |
| `NETWORK_AND_APIS.md` | `dashboard/server.py`, `core/connectivity_monitor.py`, `actions/web_search.py`, `actions/browser_control.py` | Portas, bind loopback × LAN opt-in, autenticação/tickets, APIs externas e seus limites |
| `MEMORY_AND_PERSISTENCE.md` | `memory/memory_manager.py`, `memory/config_manager.py`, `core/crypto_store.py`, `core/safe_io.py`, `core/task_persistence.py` | O que persiste, onde, com que criptografia/atomicidade, o que nunca é versionado |
| `CONCURRENCY_AND_LIFECYCLE.md` | `core/routine_engine.py`, `core/routine_scheduler.py`, `core/routine_host.py`, `core/task_manager.py`, shutdown em `main.py` | Threads/tasks, filas e limites, timeouts, ordem de desligamento e o que acontece com trabalho pendente |
| `SECURITY_MODEL.md` | `SECURITY.md`, `core/confirm.py`, `core/payload_guard.py`, `core/plugin_trust.py`, `core/plugin_runner.py`, `.gitignore` | Modelo de ameaça, gates de confirmação, sandbox de plugins, o que é segredo e onde pode viver |
| `TESTING_STRATEGY.md` | `tests/` (67 arquivos), `tests/conftest.py`, `docs/governance/CI_CD_STRATEGY.md` | O que roda em CI, o que exige hardware/serviço real, como registrar validação local |

## Ordem de produção

1. `SYSTEM_OVERVIEW.md` e `SECURITY_MODEL.md` primeiro: são os que um
   revisor de PR precisa para julgar qualquer mudança.
2. Pipeline de voz (`AUDIO_PIPELINE`, `STT`, `TTS`) após o AGY fechar as
   correções P1 de voz — documentar antes disso registraria o defeito
   como arquitetura.
3. `LLM_ORCHESTRATION`, `NETWORK_AND_APIS`, `MEMORY_AND_PERSISTENCE`,
   `CONCURRENCY_AND_LIFECYCLE` conforme cada área estabilizar.
4. `TESTING_STRATEGY.md` consolidando o que o CI já executa e o que fica
   como validação local registrada.

## Formato de cada documento

- **Atual** (comportamento verificado, com arquivo/linha de referência).
- **Limites conhecidos** (o que não funciona, não é garantido ou exige
  hardware/serviço real).
- **Proposto** (se houver), separado e rotulado, com o problema que resolve.
- Data e commit-base da verificação no topo. Documento sem commit-base
  apodrece em silêncio.
