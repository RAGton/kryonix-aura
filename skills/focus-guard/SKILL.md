---
name: focus-guard
description: |
  Intercepta mudanças de foco. Garante que a missão ativa só é trocada
  por comando explícito do usuário. Quando uma solicitação não pertence
  à missão ativa, registra a ideia em Triage sem abandonar o foco.
version: 1
---

# Focus Guard

Camada de proteção contra dispersão. Carregue esta skill sempre que o
Navigator sinalizar `FOCUS_CHANGE_DETECTED` ou quando o usuário mencionar
verbos de troca de assunto ("vamos aproveitar e…", "antes disso…",
"e se a gente…").

## Transições explícitas aceitas

Apenas estas frases mudam o estado da missão:

| Comando                | Efeito                                              |
|------------------------|-----------------------------------------------------|
| `mission continue`     | Retoma a missão ativa (no-op se já in_progress).    |
| `mission pause`        | Marca a missão ativa como `blocked` com nota "user-paused". |
| `mission switch KRY-NNN` | Promove missão KRY-NNN a ativa; a anterior vai para `pending`. |
| `mission new`          | Inicia fluxo para criar nova missão (sem mudar a ativa até confirmação). |
| `mission complete`     | Marca a missão ativa como `done` se `completion.criteria` estiver satisfeita. |

Frases casuais **não** mudam o estado. Quando o usuário tentar desviar:

```
Existe uma missão P0 ativa: <focus.mission_id> — <focus.title>.

"<solicitação>" não pertence ao escopo atual.
A solicitação foi registrada em Triage, mas a missão ativa não mudou.
```

A solicitação desviada é gravada em `.kryonix/triage.ndjson` (uma linha
JSON por evento) com timestamp ISO-8601, hash da frase, e referência à
missão ativa. Nenhum cartão Kanban é criado automaticamente — o adapter
transforma `triage.ndjson` em cartões `triage` apenas com `--apply-kanban`.

## Quando a guarda deve disparar

- O usuário pede trabalho sobre outro repo/projeto sem `mission switch`.
- O usuário pede ação da lista `focus_guard.prohibited_topics`.
- O usuário mistura verbo de implementação com verbo de exploração
  ("vamos mexer no Aura mas antes olha o Vault").
- Mais de um pedido aparece numa única mensagem sem priorização.

## Quando NÃO disparar

- O usuário responde `sim` à pergunta operacional do Navigator.
- O usuário emite um dos cinco comandos explícitos acima.
- A solicitação é puramente administrativa (commit de log, lembrete,
  anotação) — registrar em `triage.ndjson` sem bloquear.

## Restrições

- Não criar nova missão sem comando `mission new`.
- Não mover cartão para `done` sem verificar `completion.criteria`.
- Não confiar no LLM para classificar transição: o comando é textual
  e literal.