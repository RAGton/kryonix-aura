---
name: focus-guard
description: |
  Classificador determinístico de solicitações. Recebe um pedido textual,
  compara com a missão ativa (.kryonix/mission.json) e devolve uma única
  decisão: CONTINUE / RELATED_BUT_DEFER / FOCUS_CHANGE_REQUIRED /
  MISSION_MISSING / INVALID_STATE. Read-only estrito: não escreve, não
  transita missão, não cria cartões, não usa LLM externo.
version: 2
---

# Focus Guard

Camada de classificação de solicitações. Recebe um pedido textual, compara
com a missão ativa e devolve uma única decisão pública. Carregue esta skill
sempre que uma nova solicitação chegar e houver `.kryonix/mission.json`
disponível, especialmente se o pedido parecer fora do escopo da missão
ativa.

## Quando carregar

- Quando o usuário envia uma solicitação que precisa ser triada contra a
  missão ativa.
- Após o `navigator` produzir o painel "VOCÊ ESTÁ AQUI" e o agente precisar
  decidir se a nova mensagem pertence à etapa atual.
- Antes de invocar qualquer `kryx switch`, `git commit`, ou operação
  Git/Hermes que afete o estado canônico.

## Implementação

A lógica vive em `repos/kryonix-aura/scripts/kryonix-focus-guard.py`, que
importa o loader compartilhado `kryonix_state` (mesmo módulo usado pelo
checkup e pelo Navigator). O wrapper `scripts/focus-guard.sh` desta skill
apenas resolve paths e delega ao Python — sem parser, sem regra de
negócio, sem comparação textual.

```bash
# do workspace kryonix-dev:
bash repos/kryonix-aura/skills/focus-guard/scripts/focus-guard.sh \
    --workspace "$PWD" \
    --request "remover o mount incorreto"
```

ou via Hermes:

- invocar `terminal` rodando o script acima;
- refletir literalmente o painel "FOCUS GUARD" para o usuário;
- respeitar o exit code (ver tabela abaixo).

## Decisões públicas

| Decisão | Exit | Significado |
|---|---|---|
| `CONTINUE` | 0 | A solicitação pertence claramente à missão e à etapa atual. |
| `RELATED_BUT_DEFER` | 2 | Mesmo projeto, etapa diferente. Aguardar ou pedir transição. |
| `FOCUS_CHANGE_REQUIRED` | 3 | Outro projeto, item deferido, ou ambiguidade. Pedir clarificação. |
| `MISSION_MISSING` | 4 | Não existe missão ativa. Encaminhar ao `mission-manager`. |
| `INVALID_STATE` | 5 | mission.yaml legado / parse error / schema faltando campos. |

**Precedência (uma única classificação por execução):**

`prohibited_topics → match_action → match_blocker → match_file → match_project_context → FOCUS_CHANGE_REQUIRED`

Em caso de ambiguidade, o classificador **nunca** retorna `CONTINUE`.

## Funções de match (uma por concern)

- `match_explicit_topic(request, prohibited)` — substring literal; **precedência absoluta**.
- `match_action(request, action_summary)` — substring significativa, ≥2 tokens técnicos em comum, ou verbo+alvo. **NÃO** consulta `commands_allowed` (permissão operacional, não pertencimento semântico; tarefa do futuro Execution Guard).
- `match_blocker(request, blockers)` — id exato (boundary), substring ≥10, ou ≥2 tokens técnicos (summary ∨ evidence).
- `match_file(request, file_path)` — path completo, basename (boundary), ou sufixo de 2 segmentos. **Nunca** token parcial isolado.
- `match_project_context(request, project, repo, title)` — ≥1 token técnico compartilhado. **Nunca** produz `CONTINUE`.

## Painel padrão

Formato textual, copiar literalmente do stdout:

```
FOCUS GUARD

Missão ativa:     <focus.mission_id> — <focus.title>
Próxima ação:     <next_action.summary>
Solicitação:      <request>

Decisão:          <CONTINUE|RELATED_BUT_DEFER|FOCUS_CHANGE_REQUIRED|MISSION_MISSING|INVALID_STATE>
Motivo:           <reason>
Ação permitida:   <allowed_action>
Ação exigida:     <nenhuma | pedir clarificação humana antes de prosseguir>
```

Quando `mission.json` está ausente, todos os campos relacionados à missão
saem como `—` e a "Decisão" carrega `MISSION_MISSING`. Quando `mission.yaml`
legado é detectado, "Decisão" é `INVALID_STATE` e linhas extras detalham a
migração.

## Restrições (read-only estrito)

- Não escrever em disco (nem missão, nem Kanban, nem `.ndjson`, nem cache).
- Não criar, pausar, retomar, trocar ou concluir missão.
- Não criar cartões no Kanban — nem mesmo via adapter.
- Não chamar o checkup, o navigator, ou outros scripts.
- Não executar comandos externos (nada de `subprocess`).
- Não decidir prioridade, ranking ou ordem de múltiplas tarefas.
- Não usar LLM externo, embeddings ou heurística opaca.
- Não acessar a rede.

## Quando o Focus Guard **não** deve ser carregado

- Em tarefas puramente administrativas sem pedido do usuário
  (commit de log, lembrete) — registre em `triage.ndjson` se necessário,
  sem classificar.
- Quando o usuário emite um comando de transição literal
  (`mission continue`, `mission pause`, `mission switch KRY-NNN`,
  `mission new`, `mission complete`). Esses comandos **não** passam pelo
  classificador — são tratados por uma camada de transição explícita
  separada (a ser definida). O Focus Guard pode registrar a intenção
  recebida mas não deve classificar como `CONTINUE` automaticamente.
