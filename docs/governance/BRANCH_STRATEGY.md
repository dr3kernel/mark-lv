# Mark-LV — Estratégia de branches, commits e releases

## Princípios

- `main` é a única fonte de verdade e representa o estado estável integrado.
- Histórico publicado não é reescrito: sem force push, sem rebase de
  branches públicas, sem apagar tags.
- Poucas branches vivas por vez; branch é veículo de PR, não arquivo morto.
- Toda mudança entra por PR com origem identificada (humano, AGY ou outra
  frente), justificativa, arquivos afetados e resultado de testes.

## Branches

| Padrão | Uso | Vida útil |
|---|---|---|
| `main` | Estado estável integrado | Permanente |
| `governance/*` | Governança, CI, documentação de processo | Até o merge do PR |
| `recovery/*` | Etapas da recuperação técnica (AGY) | Até o merge do PR |
| `fix/<escopo>-<resumo>` | Correção isolada | Até o merge do PR |
| `feature/<resumo>` | Funcionalidade nova | Até o merge do PR |
| `docs/<resumo>` | Documentação | Até o merge do PR |
| `integration` | Somente se duas frentes precisarem convergir antes da `main` | Temporária, com dono e data de encerramento |

`integration` **não** é criada por padrão: com PRs pequenos e frequentes,
ela só adiciona um nível de merge. Criar apenas se a entrega do AGY for
grande demais para revisar de uma vez — nesse caso, ela recebe os PRs de
`recovery/*`, passa no CI completo e entra na `main` em um PR final
revisável por partes.

Regras de separação enquanto o AGY trabalha no código-fonte:

- Governança não edita `main.py`, `ui.py`, `core/`, `actions/`, `memory/`
  nem `dashboard/`; limita-se a `.github/` e `docs/governance/`
  (e, depois, `docs/architecture/`).
- Mudanças do AGY só entram no remoto com origem identificada e estado
  validado (ver `AGY_CHANGE_INTEGRATION_MATRIX.md`).
- Conflito entre frentes se resolve no PR mais novo, nunca com force push.

## Limpeza proposta do inventário atual (aguarda aprovação)

Auditoria de 2026-12-21: todas as branches estão integradas em `main`
(`ahead=0`) e 11 marcos têm tag no mesmo commit. Proposta, em ordem de
risco crescente, **nenhuma executada ainda**:

1. Remover `master` (baseline, 51 commits atrás; confunde a principal).
2. Remover branches com tag equivalente no mesmo commit
   (`etapa-3-backoff-init`, `etapa-4-1-engine`, `etapa-4-1-1-conformidade`,
   `etapa-4-2-scheduler`, `etapa-4-4a-host`, `etapa-4-4b-wiring`,
   `etapa-4-5-1-file-protection`, `backup/pre-goaway`,
   `fix/goaway-on-canonical`).
3. Remover as séries históricas `mark-lv/etapa-*` e `etapa-4-*-design`
   após registrar a tabela branch → commit neste documento ou no PR de
   limpeza. Os commits permanecem alcançáveis a partir de `main`; só os
   ponteiros somem.
4. Manter todas as 15 tags: são o registro de marcos validados
   (`*-ok`, `*-concluida`, `backup-*`).

Cada remoção é reversível enquanto o commit existir em `main`
(recriar a branch no mesmo SHA), mas só acontece com lista aprovada.

## Commits

Formato: `tipo(escopo): resumo no imperativo`, até ~72 caracteres,
corpo opcional explicando o porquê. Tipos:

`feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `security`, `chore`,
`ci`. Escopo é o módulo ou área (`dashboard`, `stt`, `routines`,
`governance`). Exemplos no padrão já usado pelo projeto:

- `fix(dashboard): bind loopback por padrão sem opt-in de LAN`
- `security(memory): mascarar segredos antes de persistir`
- `ci(governance): validar arquivos sensíveis rastreados`

Um commit = uma alteração lógica. Commit gigante misturando correção,
refatoração e documentação deve ser dividido antes do PR. Mensagens sem
prefixo (16 das 52 atuais) não se repetem daqui em diante.

## Pull Requests

- Título no mesmo formato do commit principal.
- Corpo com: origem da mudança, problema, solução, arquivos afetados,
  testes executados e resultado, risco e rollback. O template em
  `.github/pull_request_template.md` já estrutura isso.
- PR pequeno e revisável; se passar de ~400 linhas alteradas sem ser
  movimentação mecânica, justificar ou dividir.
- Merge somente com CI verde (`repo-hygiene` + `unit-subset`) e conversas
  resolvidas. Estratégia de merge: merge commit (preserva a estrutura das
  etapas) ou squash para PRs de um único tema; nunca rebase de branch
  pública compartilhada.

## Versionamento e releases

- SemVer a partir da primeira release real: `vMAJOR.MINOR.PATCH`, com tag
  anotada no commit da `main` correspondente.
- Nenhuma release fictícia: a primeira (`v0.1.0` sugerida) só sai quando o
  AGY concluir a recuperação P1 e o mantenedor validar em uso real.
- `CHANGELOG.md` no formato Keep a Changelog, atualizado no PR que muda
  comportamento, seção `Unreleased` até a release fechar a versão.
- As tags históricas `etapa-*`/`backup-*` permanecem como registro do
  desenvolvimento; não são releases e não devem ser promovidas a isso.
