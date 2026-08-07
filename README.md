# kryonix-aura

Agente **Aura** e automação operacional do ecossistema Kryonix.

Este repositório hospeda a camada de **localização, governança de foco e
produção automática de estado** do workspace. Não é um motor de tarefas;
é o *cérebro de orientação* que evita perda de contexto entre sessões.

---

## Componentes

| Caminho                                  | Função                                                       |
|------------------------------------------|--------------------------------------------------------------|
| `skills/navigator/`                      | Preflight obrigatório. Painel "VOCÊ ESTÁ AQUI" antes de responder. |
| `skills/focus-guard/`                    | Intercepta mudanças de foco. Só transições explícitas mudam a missão. |
| `scripts/kryonix-checkup.py`             | Deriva estado operacional dos repositórios e do systemd local. |
| `scripts/hermes-kanban-adapter.py`       | Projeta o estado para cartões Kanban (Hermes). Dry-run por padrão. |
| `schemas/mission-state.schema.json`      | Contrato canônico de `.kryonix/mission.json`.                |
| `examples/state.example.json`            | Exemplo versionado do estado da missão ativa.                |
| `tests/`                                 | Fixtures e testes determinísticos do checkup.                |

---

## Como o Aura usa este repositório

1. O usuário inicia um chat cujo workdir contém `.kryonix/`.
2. O Hermes carrega as skills `navigator` e (se houver desvio) `focus-guard`.
3. Antes de qualquer resposta, o Navigator imprime o painel de localização.
4. O `kryonix-checkup` é executado apenas quando o usuário pede uma
   atualização explícita — não a cada turno (custo de I/O).
5. O `hermes-kanban-adapter` só aplica cartões com `--apply-kanban`
   explícito. Sem isso, gera `kanban-candidates.json` para revisão humana.

---

## Limites explícitos (Fase B, dry-run)

- Não escreve no Kanban real.
- Não acessa Glacier nem qualquer host remoto.
- Não consulta o Vault.
- Não cria daemon, unit systemd, módulo Rust, nem integra `kryxd`.
- Não modifica projetos operacionais.
- Não cria nova branch.

A camada de execução automática (hooks, daemon, event sourcing) é
adiada para Fase D.

---

## Compatibilidade

| Componente | Versao |
|---|---|
| NixOS | 26.05 (Kryonix OS) |
| Kryonix (meta) | 26.05 |
| Python | 3.12+ (CLI scripts) |
| Shell | bash 5.x |

## Repos relacionados

Este repo integra com (cross-links via `../<repo>/README.md`):

- [`kryonix`](../kryonix/): motor / core da distro
- [`kryonixos`](../kryonixos/): downstream / hosts reais
- [`kryxd`](../kryxd/): KCP daemon + Installer + UI
- [`kryx-cli`](../kryx-cli/): CLI publicado `kryx`
- [`kryonix-brain-lightrag`](../kryonix-brain-lightrag/): RAG engine (LightRAG)
- [`kryonix-home`](../kryonix-home/): organizador de home directory
- [`kryonix-assets`](../kryonix-assets/): wallpapers, temas, branding
- [`kryonix-vault`](../kryonix-vault/): Obsidian vault (memória)

Veja [`AGENTS.md`](../../AGENTS.md) do meta-repo para a visao consolidada.

## Changelog

- **2026-08-02**: sincronizado com template canonico ([`agents/kryonix-core/README-TEMPLATE.md`](../../agents/kryonix-core/README-TEMPLATE.md)) — secao Compatibilidade + Repos relacionados adicionadas. Conteudo existente preservado.
- **2026-08-02**: Skills (navigator, focus-guard) + scripts de automacao
