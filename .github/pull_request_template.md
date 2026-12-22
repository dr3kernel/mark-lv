<!-- Título no formato: tipo(escopo): resumo — feat, fix, refactor, perf, test, docs, security, chore, ci -->

## Origem

<!-- Humano, AGY, governança ou outra frente. Se vier de pacote/patch externo, cite a linha correspondente em docs/governance/AGY_CHANGE_INTEGRATION_MATRIX.md. -->

## Problema

<!-- O que está errado ou faltando, com evidência (arquivo, log, teste que falha). -->

## Solução

<!-- O que muda e por quê esta é a correção mínima adequada. -->

## Arquivos afetados

<!-- Lista ou resumo por área. Mudança em main.py/ui.py/core/actions/memory/dashboard exige justificativa explícita enquanto houver frentes paralelas. -->

## Testes

<!-- Comandos executados e resultado. Separar: CI, testes locais, validação com hardware/serviço real. Mock não é validação de serviço externo. -->

- [ ] CI verde (`repo-hygiene` + `unit-subset`)
- [ ] Testes específicos da mudança executados
- [ ] Regressão verificada ou justificativa registrada

## Segurança e publicação

- [ ] Nenhum segredo, memória pessoal, log privado, certificado ou configuração local incluído
- [ ] Nenhuma funcionalidade desativada foi ativada automaticamente
- [ ] Fish Audio `s3-pro-free` preservado, sem fallback pago (se a área for tocada)

## Risco e rollback

<!-- O que pode quebrar, como perceber, e como reverter (revert do merge, sem force push). -->
