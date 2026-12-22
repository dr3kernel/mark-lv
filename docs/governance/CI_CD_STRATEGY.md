# Mark-LV — Estratégia de CI/CD

## Contexto e restrições

- Produção: Windows, Python 3.14.11 (informado pelo mantenedor).
- Runners públicos não têm microfone, dispositivos de áudio, credenciais
  locais nem serviços reais (Gemini, Fish Audio). CI valida o que é
  simulável; hardware e serviços reais são validação manual/local,
  registrada no PR — mock nunca é apresentado como validação real.
- Dependências são fixadas em versões exatas (`requirements.txt`,
  `requirements-dev.txt`). O CI **não** atualiza dependências; se um pin
  não existir para a plataforma/Python do runner, isso é um achado a
  tratar em PR próprio, não algo para contornar afrouxando versões em
  silêncio.

## O que foi implementado nesta entrega

Workflow `.github/workflows/ci.yml`, disparado em PR e push para `main`
e manualmente (`workflow_dispatch`), com `permissions: contents: read` e
cancelamento de execuções obsoletas do mesmo PR/branch.

### Job `repo-hygiene` (ubuntu + windows, Python 3.14)

Trava rápida e obrigatória, sem instalar dependências do projeto:

1. **Arquivos sensíveis rastreados**: reprova se qualquer arquivo
   versionado casar com padrões de segredo/dado pessoal
   (`api_keys*.json`, `.env*`, `*.key`, `*.pem`, `token*.json`,
   `client_secret*`, `credentials*.json`, `long_term.json`, `*.db`,
   `*.enc`, logs). Espelha o `.gitignore` como segunda linha de defesa.
2. **Estrutura mínima**: presença de `main.py`, `ui.py`, `core/`,
   `actions/`, `dashboard/`, `memory/`, `tests/`, `requirements.txt`,
   `requirements-dev.txt`, `SECURITY.md`.
3. **Compilação**: `compileall` em todo o código Python, nos dois SOs.

### Job `unit-subset` (ubuntu, Python 3.14)

Subconjunto curado de testes que não exige hardware, GUI nem serviços
externos, com dependências instaladas nos pins do próprio repositório
(`requirements-dev.txt` + pins de runtime necessários ao subconjunto):

`test_dashboard`, `test_memory_manager`, `test_logger`,
`test_routine_engine`, `test_routine_scheduler`, `test_routine_host`,
`test_safe_io`, `test_crypto_store`, `test_prompt_safety`,
`test_timezone_and_counting`.

Baseline local desta curadoria (Linux, Python 3.12, dependências
equivalentes): **187 testes aprovados**. A primeira execução no GitHub
valida o mesmo subconjunto em Python 3.14 com os pins exatos; divergência
aí é achado de compatibilidade, não motivo para remover teste sem registro.

Fora do subconjunto, por ora: testes que importam `ui.py`/PyQt6
(ex.: parte de `test_text_quality_and_diagnostics` e
`test_payload_guard`, que falham por ausência de PyQt6 no ambiente
mínimo — não por falha de código comprovada) e testes de áudio/hardware.
Eles entram quando houver job com dependências completas e bibliotecas
de sistema, ou validação local registrada.

## Python 3.14 nos runners

`actions/setup-python` com `python-version: "3.14"` resolve para o patch
3.14 mais recente disponível no runner/manifest. Isso **não** garante o
patch exato 3.14.11 de produção. Procedimento: após a primeira execução
verde, registrar a versão resolvida; se o mantenedor quiser paridade
exata, fixar `"3.14.11"` e tratar eventual ausência no manifest como
achado. Fixar patch sem verificar disponibilidade só troca um risco por
outro.

## Evolução planejada (não implementada ainda)

1. **Job de dependências completas** (windows-latest): instalar
   `requirements.txt` inteiro e rodar a suíte completa que não exige
   hardware, com timeout e relatório de falhas pré-existentes antes de
   virar check obrigatório.
2. **Análise estática**: `pyflakes` já está em `requirements-dev.txt`;
   rodar primeiro em modo relatório (sem reprovar) para medir o ruído
   atual, depois promover a check com escopo definido.
3. **Contratos entre módulos**: testes de import/assinatura dos pontos de
   integração (`core/`, `actions/` via `action_loader`, dashboard),
   desenhados com o AGY após a recuperação, para não congelar contrato
   que ainda vai mudar.
4. **Pin de actions por SHA** após a primeira execução verde, como
   endurecimento de supply chain.
5. **CD**: nenhum deploy automático. Release é manual, com tag e
   changelog (ver `BRANCH_STRATEGY.md`); empacotamento Windows é etapa
   posterior à estabilização.

## Critério para check obrigatório

Um job só vira obrigatório na proteção da `main` depois de verde de forma
estável em PRs reais. Começar com `repo-hygiene` e `unit-subset`; promover
os demais um a um, registrando a decisão no PR correspondente.
