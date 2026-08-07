---
name: navigator
description: |
  Preflight obrigatório para qualquer sessão Kryonix. Localiza o estado
  operacional antes de responder. Lê .kryonix/mission.json, observed-state.json
  e kanban-candidates.json, e produz o painel "VOCÊ ESTÁ AQUI" via
  scripts/navigator-status.sh. Nunca implementa; nunca commita; nunca muda
  foco sem transição explícita; nunca escreve em disco.
version: 1
---

# Navigator

Localizador de estado operacional do workspace Kryonix. Carregue esta skill
no início de **toda sessão** que atue sobre `kryonix-dev`. Se a skill
`focus-guard` estiver disponível, carregue-a também.

## Quando carregar

- Em qualquer chat cujo diretório de trabalho contenha um `.kryonix/`.
- Antes de responder a primeira pergunta do usuário.
- Após qualquer operação destrutiva aprovada (commit, switch, restart).

## Implementação

A lógica vive em `repos/kryonix-aura/scripts/kryonix-navigator.py`, que
importa o loader compartilhado `kryonix_state` (mesmo módulo usado pelo
`kryonix-checkup`). O wrapper `scripts/navigator-status.sh` desta skill
apenas resolve paths e delega ao Python — sem parser, sem regra de
negócio, sem comparação de estado.

```bash
# do workspace kryonix-dev:
bash repos/kryonix-aura/skills/navigator/scripts/navigator-status.sh \
    --workspace "$PWD"
```

ou via Hermes:

- invocar `terminal` rodando o script acima;
- refletir o painel literalmente para o usuário.

## Fluxo

1. Verificar a presença de `.kryonix/mission.json` no workspace.
   - Ausente → classificar `MISSION_MISSING` (exit 4). Responder com a
     orientação padrão: "Nenhuma missão ativa encontrada. O mission-manager
     deve criar ou selecionar uma missão."
   - Se houver apenas `mission.yaml` legado → classificar `INVALID_STATE`
     (exit 5) com a mesma mensagem de migração manual usada pelo checkup.
2. Validar `mission.json` contra `schemas/mission-state.schema.json`.
   - Inválido → classificar `SCHEMA_ERROR` (exit 6) e listar os campos
     obrigatórios faltantes.
3. Verificar a presença de `.kryonix/observed-state.json`.
   - Ausente → classificar `OBSERVATION_MISSING` (exit 5) e orientar a
     executar `kryonix-checkup.py` para materializar a observação.
4. Ler `.kryonix/kanban-candidates.json` quando existir (opcional, silencioso).
5. Comparar missão com observação:
   - `branch` esperada vs observada
   - `detached` flag
   - `clean` (working tree)
   - `ahead`/`behind`
   - `divergence_count` do workspace
6. Classificar a localização em `ALIGNED`, `BLOCKED`, `DRIFT_DETECTED`,
   `MISSION_MISSING`, `OBSERVATION_MISSING` ou `INVALID_STATE`.
7. Emitir o painel **antes** de qualquer outra resposta.

## Exit codes

| Código | Classificação |
|---|---|
| 0 | ALIGNED |
| 2 | BLOCKED |
| 3 | DRIFT_DETECTED |
| 4 | MISSION_MISSING |
| 5 | INVALID_STATE (yaml legado / parse error / schema faltando campos) |
| 6 | OBSERVATION_MISSING |

**Precedência (uma única classificação por execução):**
`MISSION_MISSING > INVALID_STATE > OBSERVATION_MISSING > BLOCKED > DRIFT_DETECTED > ALIGNED`

Erros de schema NÃO são classificação pública: aparecem como detalhes dentro
de `INVALID_STATE`, listados em "Detalhes do erro de schema" no painel.

## Painel padrão

Formato textual, copiar literalmente do stdout do wrapper. Campos sempre
presentes (mesmo quando vazios):

```
📍 VOCÊ ESTÁ AQUI

Projeto:           <focus.project>
Missão:            <focus.mission_id> — <focus.title>
Status:            <focus.status>
Prioridade:        <focus.priority>
Etapa:             <focus.step.current>/<focus.step.total>
Host:              <location.host>
Repositório:       <location.repository>
Branch esperada:   <location.branch>
Branch observada:  <actual branch | DETACHED | —>
Arquivo principal: <location.file>
Bloqueador:        <blocker declarado; ou divergences>
Próxima ação:      <next_action.summary>
Riscos do workspace (<checked_at>): <lista de kinds>
Não fazer agora:
- [focus-guard] <prohibited_topic>
- <kanban candidate title>  [<repo>]

Classificação:     <ALIGNED|BLOCKED|DRIFT_DETECTED|MISSION_MISSING|...>
```

Quando `mission.json` não existe, todos os campos acima saem como `—` e a
linha "Classificação" carrega o motivo da ausência.

## Restrições (read-only estrito)

- Não executar comandos remotos (sem `ssh`, `scp`, `rsync`).
- Não consultar o Glacier.
- Não escrever no Vault.
- Não criar cartões no Kanban — apenas listar `kanban-candidates.json`.
- Não modificar `.kryonix/mission.json`; é fonte canônica humana.
- Não chamar `kryonix-checkup.py` em modo apply — só ler artefatos já
  materializados em `.kryonix/`.
- Não corrigir drift — apenas relatar.
- Toda escrita fica restrita a stdout/stderr.
