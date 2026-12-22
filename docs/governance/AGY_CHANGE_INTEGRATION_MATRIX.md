# Mark-LV — Matriz de integração das mudanças do AGY

## Situação

Existem três estados do Mark-LV que precisam convergir sem perda:

1. **Repositório público**: `main@22e53ce`, 52 commits, auditado em
   `REPOSITORY_GOVERNANCE_REPORT.md`.
2. **Pacote local de transferência** (fora do repositório, no computador
   do mantenedor): `modified-tracked-files.patch` (36 arquivos),
   `untracked-files-safe.zip` (70 arquivos), `manifest.json` e
   `SHA256SUMS.txt`, gerados antes da publicação.
3. **Recuperação em andamento pelo AGY** sobre o código-fonte local,
   ainda não entregue ao repositório.

Esta frente de governança **não tem acesso** ao pacote local nem ao
trabalho em andamento do AGY. Portanto, nenhuma linha desta matriz afirma
conteúdo, hash ou conflito ainda não verificado. A matriz define o
procedimento e os critérios; as células são preenchidas com evidência
quando cada artefato for entregue.

## Procedimento de recebimento (por artefato)

1. Registrar origem, data, commit-base declarado e responsável.
2. Verificar integridade: hashes do `manifest.json`/`SHA256SUMS.txt`
   contra os arquivos recebidos, antes de qualquer leitura de conteúdo.
3. Patch: `git apply --check` e `git apply --stat` sobre o commit-base
   declarado — somente leitura, nunca aplicação automática.
4. Não rastreados: inventário nome/tamanho × arquivos rastreados em
   `main` (novo, duplicado, divergente, resíduo).
5. Triagem de publicação: varredura de segredos e dados pessoais
   (relato por arquivo/linha, nunca o valor). Repositório é público;
   branch temporária também é publicação.
6. Classificação de cada arquivo (tabela abaixo) e só então integração,
   em commits lógicos via branch `recovery/*` + PR com CI verde.

## Classificação

| Classe | Critério | Destino |
|---|---|---|
| Funcionalidade a incorporar | Comportamento ausente em `main`, sem dado privado | `recovery/*` → PR |
| Correção já realizada | Equivalente já existe em `main` ou na entrega do AGY | Registrar equivalência; não duplicar |
| Teste | Cobre comportamento incorporado ou existente | Junto do PR do comportamento |
| Documentação | Descreve estado real verificável | `docs/` via PR |
| Artefato local | Gerado em runtime, cache, build, backup | Não versionar; confirmar no `.gitignore` |
| Não publicar | Segredo, memória pessoal, log privado, certificado, configuração local | Quarentena local; nunca entra no remoto |

## Matriz de compatibilidade

Preencher com evidência na entrega de cada artefato. Estados possíveis:
`pendente`, `verificado`, `conflito`, `equivalente`, `descartado com aprovação`.

| Item | Pacote original | Repositório público | Entrega do AGY | Estado |
|---|---|---|---|---|
| Patch de 36 arquivos modificados | Não recebido | Base `22e53ce` verificada | Em andamento | pendente |
| 70 arquivos não rastreados | Não recebido | 178 rastreados inventariados | Em andamento | pendente |
| `manifest.json` / `SHA256SUMS.txt` | Não recebido | — | — | pendente |
| Relatório forense (MLV-01…18) | Não recebido | Problemas P1–P3 conhecidos só pelos títulos | Correções em andamento | pendente |
| Fish Audio `s3-pro-free` | Localização desconhecida | **Ausente** no commit-base (busca em todo o Python: 0 ocorrências) | Preservar sem fallback pago | pendente — localizar antes de integrar |
| Dashboard (MLV-03) | Configuração local desconhecida | Bind loopback por padrão, LAN opt-in, tickets e validação de origem já na base | Causa-raiz a confirmar | pendente |
| Filas sem limite (MLV-11) | — | Confirmado em parte na base: fila de comandos do dashboard, `audio_in_queue` e fila do worker SAPI5 sem `maxsize` | Correção com o AGY | verificado (base) |

## Regras de convergência

- Nada do pacote ou do AGY é integrado enquanto estiver em edição ativa
  na outra frente; integração acontece sobre entrega congelada e
  identificada (commit, patch ou zip com hash).
- Conflito entre pacote original e entrega do AGY: a entrega do AGY é a
  evolução pretendida; o pacote serve como evidência do estado anterior.
  Divergência funcional entre os dois é registrada nesta matriz, não
  resolvida em silêncio.
- Funcionalidade existente não é descartada por omissão: item do pacote
  sem equivalente na entrega do AGY exige decisão explícita do
  mantenedor antes de ser abandonado.
- Cada PR de integração referencia a linha correspondente desta matriz e
  atualiza seu estado no mesmo PR.
