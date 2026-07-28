---
name: navigator
description: |
  Preflight obrigatório para qualquer sessão Kryonix. Localiza o estado
  operacional antes de responder. Lê .kryonix/mission.yaml, o último
  checkup em .kryonix/checkups/, e produz o painel "VOCÊ ESTÁ AQUI".
  Nunca implementa; nunca commita; nunca muda foco sem transição explícita.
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

## Fluxo

1. Verificar a presença de `.kryonix/mission.json` no workspace.
   - Ausente → responder exatamente:
     `Navigator: nenhum mission.json em <caminho>. Copie examples/state.example.json para .kryonix/mission.json e personalize.`
   - Presente → seguir.
2. Validar `mission.json` contra `schemas/mission-state.schema.json`.
   - Inválido → listar os erros do validador e parar.
3. Ler o checkup mais recente em `.kryonix/checkups/*.json`.
   - Ausente → registrar `last_checkup: never` no painel e seguir.
   - Presente → usar `observed_at` e `divergences` para enriquecer o painel.
4. Produzir o painel **antes** de qualquer outra resposta.

## Painel padrão

Formato textual, copiar literalmente:

```
📍 VOCÊ ESTÁ AQUI

Projeto:      <focus.project>
Missão:       <focus.mission_id> — <focus.title>
Status:       <focus.status>
Prioridade:   <focus.priority>
Etapa:        <focus.step.current>/<focus.step.total>

Repo:         <location.repository>
Branch:       <location.branch>
Host:         <location.host>
Arquivo:      <location.file>

Bloqueador(es):
- <blocker.id>: <blocker.summary>

Próxima ação:
<next_action.summary>

Não fazer agora:
- <cada item de focus_guard.prohibited_topics>

Último checkup: <last_checkup ou never>
Divergências:    <count de divergences, ou none>
```

## Pergunta operacional obrigatória

Após o painel, fazer **exatamente uma** pergunta:

```
A solicitação atual pertence à missão ativa (<focus.mission_id>)?
```

- Resposta **sim** → seguir o `next_action.commands_allowed`.
- Resposta **não** → responder `FOCUS_CHANGE_DETECTED` e passar o controle
  à skill `focus-guard`.
- Resposta ambígua → pedir clarificação com as opções explícitas
  `continue | pause | switch | new`.

## Restrições

- Não executar comandos remotos.
- Não consultar o Glacier.
- Não escrever no Vault.
- Não criar cartões no Kanban — apenas listar `kanban-candidates.json`.
- Não modificar `.kryonix/mission.json`; é fonte canônica humana.
- Toda escrita permitida fica restrita a `.kryonix/checkups/`.