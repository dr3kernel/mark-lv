# Mark-LV — Relatório de governança do repositório

Auditoria somente-leitura realizada em 2026-12-21 sobre o repositório público
`dr3kernel/mark-lv`, com verificação direta no GitHub e em clone local.
Nenhum arquivo de produção foi alterado nesta frente; o AGY é o responsável
pela recuperação do código-fonte em paralelo.

## Estado verificado

| Item | Valor verificado |
|---|---|
| Visibilidade | Público |
| Branch padrão | `main` |
| HEAD de `main` | `22e53ce03581ccb40b57fbf4a2ba8b9a0ffd2d3c` (`feat(routines): add manage_routine action`) |
| Commits alcançáveis de `main` | 52 |
| Commits em todas as refs | 52 (nenhum commit fora da ancestralidade de `main`) |
| Branches remotas | 32, incluindo `main`, `master` e `recovery/transfer-audit` |
| Tags | 15, todas ancestrais de `main` |
| Pull Requests (histórico) | 0 |
| Arquivos rastreados | 178 (150 Python, 67 arquivos de teste) |
| `.github/` | Ausente antes desta entrega |
| Arquivos sensíveis rastreados (por nome) | Nenhum encontrado |

O inventário informado no briefing (31 branches, 15 tags, 52 commits)
confere com o estado anterior a esta operação; a 32ª branch é
`recovery/transfer-audit`, criada na etapa anterior a partir do commit-base,
sem commits próprios. Esta entrega adiciona `governance/repository-foundation`.

## Histórico

- Período dos commits (datas de autor): 2026-10-17 a 2026-10-27.
- Autoria: identidade única em todos os 52 commits, com e-mail local não
  verificável (`@local`). Recomendação: configurar nome/e-mail estáveis
  (idealmente o e-mail `noreply` do GitHub) nos próximos commits, para
  rastreabilidade sem expor e-mail pessoal. O histórico existente **não**
  deve ser reescrito para corrigir isso.
- Evolução por etapas, legível nos nomes de branches/tags e nas mensagens:
  baseline (etapa 0) → dashboard seguro e execução controlada (1–2) →
  sessão/backoff (3) → logger e testes (4) → auditorias e hardening
  (5.0–5.7: exec, persistência, prompt injection, sandbox de plugins,
  criptografia de memória) → empacotamento e estresse de áudio (6.x) →
  motor de rotinas (4.0–4.5.2, numeração paralela) → `manage_routine`.
- Mensagens de commit: 15 `feat`, 15 `docs`, 3 `fix`, 2 `tests`, 1 `chore`
  e 16 sem prefixo convencional. A convenção emergente é boa; falta
  uniformizar (ver `BRANCH_STRATEGY.md`, seção de commits).

## Branches e tags: redundância sem perda

Fato central da auditoria: **todas as branches remotas estão integradas**
(`ahead=0` em relação a `main`) e todas as tags apontam para ancestrais de
`main`. Não existe trabalho publicado fora da `main`. Consequências:

- `master` aponta para o commit baseline (`0f294ac`), 51 commits atrás.
  É redundante e confunde a branch principal; candidata a remoção após
  aprovação explícita.
- As séries `mark-lv/etapa-*` (16), `etapa-4-*` (10), `fix/goaway-*` (2) e
  `backup/pre-goaway` (1) são marcos históricos já absorvidos. Várias têm
  tag equivalente no mesmo commit (ex.: `etapa-4-1-engine` e
  `etapa-4-1-ok`), ou seja, a rastreabilidade sobrevive na tag.
- Nenhuma branch ou tag foi apagada nesta operação. A proposta de limpeza
  está em `BRANCH_STRATEGY.md` e depende de lista aprovada pelo mantenedor.

## Proteção do repositório

Verificado: a integração disponível para esta operação **não expõe**
configuração de branch protection nem rulesets (as ferramentas de escrita
cobrem branches, arquivos, PRs e merges). Portanto, a proteção da `main`
não foi configurada automaticamente — afirmar o contrário seria falso.

Configuração recomendada, a aplicar pelo mantenedor em
Settings → Branches (ou Rulesets), nesta ordem:

1. Exigir Pull Request antes de merge em `main` (sem aprovação obrigatória
   de terceiros enquanto o projeto for de mantenedor único; a exigência de
   PR já cria revisão, CI e registro).
2. Exigir status checks: `repo-hygiene` e `unit-subset` (ver
   `CI_CD_STRATEGY.md`), com branch atualizada antes do merge.
3. Bloquear force push e deleção da `main`.
4. Exigir resolução de conversas do PR.
5. Ativar secret scanning e push protection (Settings → Code security),
   disponíveis para repositórios públicos.
6. Não exigir CODEOWNERS por enquanto: com mantenedor único, isso só cria
   fricção; reavaliar se houver colaboradores.

Enquanto a proteção não estiver ativa, a regra operacional desta frente é:
nenhum push direto em `main`; tudo via branch + PR.

## Segurança de publicação

- O `.gitignore` atual já é forte: cobre `api_keys*.json`, certificados e
  chaves, sessão vinculada do WhatsApp, tokens OAuth, `.env*`, memória
  pessoal (`long_term.json`, `*.db`, `*.enc`), logs e artefatos de runtime.
- A varredura de nomes rastreados não encontrou arquivo sensível.
- O CI desta entrega adiciona uma trava automática: qualquer arquivo
  rastreado com nome sensível reprova o PR (ver `CI_CD_STRATEGY.md`).
- Regra permanente: memória pessoal, logs privados, certificados,
  configurações locais e credenciais nunca entram no repositório, nem em
  branch temporária — branch pública também é publicação.

## Riscos e lacunas

1. Sem branch protection ativa, a `main` depende de disciplina, não de trava.
2. Sem CI até esta entrega, os 67 arquivos de teste não eram executados
   automaticamente em nenhum PR (não houve PRs).
3. Dependências fixadas em versões exatas, mas sem verificação automática
   de disponibilidade/compatibilidade com Python 3.14.
4. `main.py` (3.850 linhas) e `ui.py` (6.068 linhas) concentram risco de
   conflito entre frentes paralelas; a separação AGY × governança mitiga
   isso nesta fase, mas a modularização gradual continua necessária
   (responsabilidade do AGY, fora desta frente).
5. Releases: nenhuma release foi criada nesta operação e o estado de
   releases não foi alterado. Versionamento proposto em
   `BRANCH_STRATEGY.md`, sem releases fictícias.
