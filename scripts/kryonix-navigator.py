"""kryonix-navigator: localizador de estado operacional do workspace Kryonix.

Responsabilidade única:
  - ler .kryonix/mission.json (canônica humana);
  - ler .kryonix/observed-state.json (produzido pelo checkup);
  - ler .kryonix/kanban-candidates.json (produzido pelo checkup, opcional);
  - comparar intenção declarada com realidade observada;
  - emitir o painel "VOCÊ ESTÁ AQUI";
  - retornar exit code determinístico.

O Navigator NÃO:
  - escreve em disco (nada: nem missão, nem estado, nem Kanban, nem cache);
  - chama o checkup em modo apply — só lê artefatos já materializados;
  - corrige drift — apenas relata;
  - toca Git, systemd, Vault, Kanban ou hosts remotos;
  - prioriza tarefas — candidatos Kanban são listados, não ranqueados.

Política de missões legadas:
  - se existir somente mission.yaml (não mission.json), o Navigator trata
    isso como INVALID_STATE com a mesma orientação de migração manual que
    o checkup já emite. Esta é uma decisão deliberada: o código, os testes
    e o schema vivo assumem JSON.

Exit codes (contrato canônico):
  0  ALIGNED          — tudo bate, sem risco de workspace
  2  BLOCKED          — workspace reportou risco, missão não pode prosseguir
  3  DRIFT_DETECTED   — campos da missão divergem do observado
  4  MISSION_MISSING  — mission.json ausente (orienta ao mission-manager)
  5  INVALID_STATE    — mission.yaml legado, mission.json inválido (parse),
                        ou schema inválido (campos obrigatórios ausentes)
  6  OBSERVATION_MISSING — mission.json válido, mas observed-state.json ausente

Precedência de classificação (uma única classificação por execução):
  MISSION_MISSING  >  INVALID_STATE  >  OBSERVATION_MISSING  >  BLOCKED
                  >  DRIFT_DETECTED  >  ALIGNED

Erros de schema NÃO são classificação pública: aparecem como detalhes
dentro de INVALID_STATE, OBSERVATION_MISSING, ou MISSION_MISSING conforme
o arquivo que falhou.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from kryonix_state import kryonix_dir, load_mission


# Exit codes documentados. Mantidos como constantes para o wrapper e testes.
EXIT_ALIGNED = 0
EXIT_BLOCKED = 2
EXIT_DRIFT = 3
EXIT_MISSION_MISSING = 4
EXIT_INVALID_STATE = 5
EXIT_OBSERVATION_MISSING = 6


# Classificações públicas (uma única por execução).
CLS_ALIGNED = "ALIGNED"
CLS_BLOCKED = "BLOCKED"
CLS_DRIFT = "DRIFT_DETECTED"
CLS_MISSION_MISSING = "MISSION_MISSING"
CLS_INVALID_STATE = "INVALID_STATE"
CLS_OBSERVATION_MISSING = "OBSERVATION_MISSING"


# ---------------------------------------------------------------------------
# IO — somente leitura. Não há safe_write aqui: nada é gravado.
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> dict[str, Any] | None:
    """Lê um JSON. Retorna None se ausente. Levanta json.JSONDecodeError se inválido."""
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _mission_yaml_only(workspace: Path) -> bool:
    """Detecta estado legado: mission.yaml presente, mission.json ausente."""
    base = kryonix_dir(workspace)
    return (base / "mission.yaml").exists() and not (base / "mission.json").exists()


def _required_mission_fields() -> tuple[tuple[str, ...], ...]:
    """Caminhos de campos obrigatórios no mission.json, em notação dotted."""
    return (
        ("focus", "project"),
        ("focus", "mission_id"),
        ("focus", "title"),
        ("focus", "status"),
        ("focus", "priority"),
        ("location", "repository"),
        ("location", "branch"),
    )


def _validate_mission_schema(mission: dict[str, Any]) -> list[str]:
    """Retorna lista de erros. Lista vazia = válido."""
    errors: list[str] = []
    for path in _required_mission_fields():
        cur: Any = mission
        ok = True
        for key in path:
            if not isinstance(cur, dict) or key not in cur:
                ok = False
                errors.append(".".join(path))
                break
            cur = cur[key]
        if ok and (cur is None or cur == ""):
            errors.append(".".join(path))
    return errors


# ---------------------------------------------------------------------------
# Comparação e classificação
# ---------------------------------------------------------------------------


def _classify(
    mission: dict[str, Any],
    observed: dict[str, Any] | None,
) -> tuple[str, list[str]]:
    """Classifica a localização.

    Retorna (status, lista_de_divergências_textuais).
    status ∈ {ALIGNED, DRIFT_DETECTED, BLOCKED}
    """
    divs: list[str] = []
    repos = (observed or {}).get("repos", {}) or {}
    repo_name = mission.get("location", {}).get("repository", "")
    expected_branch = mission.get("location", {}).get("branch", "")

    actual = repos.get(repo_name)
    if not actual or not actual.get("present", False):
        divs.append(f"repo '{repo_name}' ausente ou não-present no observed-state")
    else:
        # branch
        if actual.get("branch") != expected_branch:
            divs.append(
                f"branch em '{repo_name}': esperado '{expected_branch}', "
                f"observado '{actual.get('branch')}'"
            )
        # detached
        if actual.get("detached"):
            divs.append(f"HEAD detached em '{repo_name}'")
        # working tree
        if not actual.get("clean", True):
            divs.append(
                f"working tree sujo em '{repo_name}': "
                f"{actual.get('modified', 0)} modified, "
                f"{actual.get('untracked', 0)} untracked"
            )
        # ahead/behind
        if actual.get("ahead", 0) or actual.get("behind", 0):
            divs.append(
                f"'{repo_name}' {actual.get('ahead', 0)} ahead / "
                f"{actual.get('behind', 0)} behind upstream"
            )

    # blockers da missão não são drift; workspace_risks do checkup viram BLOCKED
    workspace_risks = (observed or {}).get("divergence_count", 0)
    if divs:
        return ("DRIFT_DETECTED", divs)
    if workspace_risks > 0:
        return ("BLOCKED", [f"workspace reportou {workspace_risks} divergência(s)"])
    return ("ALIGNED", [])


# ---------------------------------------------------------------------------
# Renderização do painel
# ---------------------------------------------------------------------------


def _value(mission: dict[str, Any], path: tuple[str, ...], default: str = "—") -> str:
    cur: Any = mission
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    if cur is None or cur == "":
        return default
    return str(cur)


def _observed_branch(observed: dict[str, Any] | None, repo_name: str) -> str:
    if observed is None:
        return "—"
    repos = observed.get("repos", {}) or {}
    actual = repos.get(repo_name, {})
    if not actual.get("present", False):
        return "—"
    if actual.get("detached"):
        # sem SHA aqui — só a flag; SHA ficaria no observed-state
        return "DETACHED"
    return actual.get("branch") or "—"


def _observed_workspace_risks(observed: dict[str, Any] | None) -> list[str]:
    if observed is None:
        return []
    divs = observed.get("divergences", []) or []
    return [f"{d.get('kind', '?')}" for d in divs]


def _kanban_titles(candidates_doc: dict[str, Any] | None) -> list[str]:
    if not candidates_doc:
        return []
    out: list[str] = []
    for c in candidates_doc.get("candidates", []) or []:
        title = c.get("title", "?")
        repo = c.get("evidence", {}).get("repo") or c.get("repo") or ""
        if repo:
            out.append(f"{title}  [{repo}]")
        else:
            out.append(title)
    return out


def render_panel(
    mission: dict[str, Any],
    observed: dict[str, Any] | None,
    candidates: dict[str, Any] | None,
    classification: str,
    divs: list[str],
) -> str:
    focus = mission.get("focus", {}) or {}
    location = mission.get("location", {}) or {}
    blockers = mission.get("blockers", []) or []
    next_action = mission.get("next_action", {}) or {}
    guard = mission.get("focus_guard", {}) or {}

    repo_name = location.get("repository", "—")
    branch_exp = location.get("branch", "—")
    branch_obs = _observed_branch(observed, repo_name)

    # Bloqueadores: prioriza blockers declarados; se vazio, usa divergences como
    # resumo de risco (sem alterar a classificação).
    if blockers:
        blocker_text = "; ".join(
            f"{b.get('id', '?')}: {b.get('summary', '?')}" for b in blockers
        )
    elif divs:
        blocker_text = "; ".join(divs)
    else:
        blocker_text = "nenhum"

    # Riscos do workspace: lista legível de divergences do observed-state.
    risks = _observed_workspace_risks(observed)
    risks_text = ", ".join(risks) if risks else "nenhum"

    # Não fazer agora: prohibited_topics da missão + títulos de kanban-candidates.
    not_now: list[str] = []
    for t in (guard.get("prohibited_topics", []) or []):
        not_now.append(f"[focus-guard] {t}")
    not_now.extend(_kanban_titles(candidates))
    not_now_text = "\n".join(f"- {x}" for x in not_now) if not_now else "nenhum"

    step = focus.get("step", {}) or {}
    etapa = f"{step.get('current', '—')}/{step.get('total', '—')}"

    last_checkup = (observed or {}).get("checked_at", "never")

    lines: list[str] = []
    lines.append("📍 VOCÊ ESTÁ AQUI")
    lines.append("")
    lines.append(f"Projeto:           {focus.get('project', '—')}")
    lines.append(f"Missão:            {focus.get('mission_id', '—')} — {focus.get('title', '—')}")
    lines.append(f"Status:            {focus.get('status', '—')}")
    lines.append(f"Prioridade:        {focus.get('priority', '—')}")
    lines.append(f"Etapa:             {etapa}")
    lines.append(f"Host:              {location.get('host', '—')}")
    lines.append(f"Repositório:       {repo_name}")
    lines.append(f"Branch esperada:   {branch_exp}")
    lines.append(f"Branch observada:  {branch_obs}")
    lines.append(f"Arquivo principal: {location.get('file', '—')}")
    lines.append(f"Bloqueador:        {blocker_text}")
    lines.append(f"Próxima ação:      {next_action.get('summary', '—')}")
    lines.append(f"Riscos do workspace ({last_checkup}): {risks_text}")
    lines.append("Não fazer agora:")
    lines.append(not_now_text)
    lines.append("")
    lines.append(f"Classificação:     {classification}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Orquestração
# ---------------------------------------------------------------------------


def _emit_no_mission(workspace: Path, reason: str) -> int:
    """Painel quando não há mission.json (legado ou ausente).

    reason ∈ {"MISSION_MISSING", "INVALID_STATE"}
    """
    lines = [
        "📍 VOCÊ ESTÁ AQUI",
        "",
        "Projeto:           —",
        "Missão:            nenhuma",
        "Status:            —",
        "Prioridade:        —",
        "Etapa:             —",
        "Host:              —",
        "Repositório:       —",
        "Branch esperada:   —",
        "Branch observada:  —",
        "Arquivo principal: —",
        "Bloqueador:        —",
        "Próxima ação:      —",
        "Riscos do workspace: —",
        "Não fazer agora:",
        "- nenhuma missão ativa encontrada",
        "",
        f"Classificação:     {reason}",
        "",
        f"Motivo: {reason}",
        "Workspace: " + str(workspace),
    ]
    if reason == CLS_MISSION_MISSING:
        lines.extend([
            "",
            "Orientação: Nenhuma missão ativa encontrada. O mission-manager deve",
            "criar ou selecionar uma missão.",
        ])
    elif reason == CLS_INVALID_STATE:
        lines.extend([
            "",
            "Orientação: estado canônico ausente ou inválido. Detalhes abaixo.",
        ])
    if reason == CLS_INVALID_STATE and _mission_yaml_only(workspace):
        lines.extend([
            "",
            "Migração pendente: mission.yaml detectado em vez de mission.json.",
            "Migre manualmente: copie o conteúdo para mission.json usando",
            "examples/state.example.json como molde e apague mission.yaml.",
        ])
    print("\n".join(lines))
    if reason == CLS_MISSION_MISSING:
        return EXIT_MISSION_MISSING
    return EXIT_INVALID_STATE


def _emit_invalid_state(workspace: Path, mission: dict[str, Any] | None,
                        reason: str, details: list[str]) -> int:
    """Painel para INVALID_STATE com sub-motivo (yaml legado, parse, schema)."""
    # Quando mission é None (yaml legado), mostramos tudo "—".
    location = (mission or {}).get("location", {}) or {}
    focus = (mission or {}).get("focus", {}) or {}
    next_action = (mission or {}).get("next_action", {}) or {}
    lines = [
        "📍 VOCÊ ESTÁ AQUI",
        "",
        f"Projeto:           {focus.get('project', '—')}",
        f"Missão:            {focus.get('mission_id', '—')} — "
        f"{focus.get('title', '—')}",
        f"Status:            {focus.get('status', '—')}",
        f"Prioridade:        {focus.get('priority', '—')}",
        "Etapa:             —",
        f"Host:              {location.get('host', '—')}",
        f"Repositório:       {location.get('repository', '—')}",
        f"Branch esperada:   {location.get('branch', '—')}",
        "Branch observada:  —",
        f"Arquivo principal: {location.get('file', '—')}",
        "Bloqueador:        —",
        f"Próxima ação:      {next_action.get('summary', '—')}",
        "Riscos do workspace: —",
        "Não fazer agora:",
        "- estado canônico inválido (ver detalhes)",
        "",
        f"Classificação:     {CLS_INVALID_STATE}",
        "",
        f"Motivo: {reason}",
        "Workspace: " + str(workspace),
    ]
    if details:
        lines.append("")
        lines.append("Detalhes do erro de schema:")
        for d in details:
            lines.append(f"  - {d}")
    if reason == "yaml_legacy":
        lines.extend([
            "",
            "Migração pendente: mission.yaml detectado em vez de mission.json.",
            "Migre manualmente: copie o conteúdo para mission.json usando",
            "examples/state.example.json como molde e apague mission.yaml.",
        ])
    elif reason == "json_parse_error":
        lines.extend([
            "",
            "Orientação: mission.json existe mas não é JSON válido.",
            "Corrija a sintaxe ou apague o arquivo para acionar MISSION_MISSING.",
        ])
    elif reason == "schema_missing_fields":
        lines.extend([
            "",
            "Orientação: mission.json é JSON válido mas faltam campos obrigatórios.",
            "Veja 'Detalhes do erro de schema' acima.",
        ])
    print("\n".join(lines))
    return EXIT_INVALID_STATE


def _emit_observation_missing(workspace: Path, mission: dict[str, Any]) -> int:
    """Quando mission.json é válido mas observed-state.json não existe."""
    location = mission.get("location", {}) or {}
    focus = mission.get("focus", {}) or {}
    next_action = mission.get("next_action", {}) or {}
    lines = [
        "📍 VOCÊ ESTÁ AQUI",
        "",
        f"Projeto:           {focus.get('project', '—')}",
        f"Missão:            {focus.get('mission_id', '—')} — "
        f"{focus.get('title', '—')}",
        f"Status:            {focus.get('status', '—')}",
        f"Prioridade:        {focus.get('priority', '—')}",
        "Etapa:             —",
        f"Host:              {location.get('host', '—')}",
        f"Repositório:       {location.get('repository', '—')}",
        f"Branch esperada:   {location.get('branch', '—')}",
        "Branch observada:  —",
        f"Arquivo principal: {location.get('file', '—')}",
        "Bloqueador:        nenhum",
        f"Próxima ação:      {next_action.get('summary', '—')}",
        "Riscos do workspace (never): —",
        "Não fazer agora:",
        "- nenhum candidato registrado (re-rode checkup)",
        "",
        f"Classificação:     {CLS_OBSERVATION_MISSING}",
        "",
        "Orientação: Nenhuma observação disponível. Rode kryonix-checkup.py",
        "para materializar observed-state.json e kanban-candidates.json.",
    ]
    print("\n".join(lines))
    return EXIT_OBSERVATION_MISSING


def run(workspace: Path) -> int:
    """Lógica principal. Retorna o exit code.

    Precedência (uma única classificação por execução):
      MISSION_MISSING > INVALID_STATE > OBSERVATION_MISSING
                      > BLOCKED > DRIFT_DETECTED > ALIGNED
    """
    workspace = workspace.resolve()

    # 1. mission ausente (yaml-only → INVALID_STATE; sem nada → MISSION_MISSING)
    if _mission_yaml_only(workspace):
        return _emit_invalid_state(
            workspace, None, "yaml_legacy",
            ["mission.yaml detectado; mission.json ausente"],
        )
    if not (kryonix_dir(workspace) / "mission.json").exists():
        return _emit_no_mission(workspace, CLS_MISSION_MISSING)

    # 2. mission presente: parse + schema + observação
    try:
        mission = load_mission(workspace)
    except json.JSONDecodeError as exc:
        return _emit_invalid_state(
            workspace, None, "json_parse_error",
            [f"mission.json inválido: {exc}"],
        )

    errors = _validate_mission_schema(mission)
    if errors:
        return _emit_invalid_state(
            workspace, mission, "schema_missing_fields",
            [f"campo obrigatório ausente: {e}" for e in errors],
        )

    # 3. observed-state.json (mission válida não implica observação válida)
    base = kryonix_dir(workspace)
    try:
        observed = _read_json(base / "observed-state.json")
    except json.JSONDecodeError as exc:
        # observed-state.json presente mas sintaticamente inválido:
        # ainda é OBSERVATION_MISSING do ponto de vista do Navigator
        # (não há dados utilizáveis). Detalhe vai no painel.
        print(
            f"warning: observed-state.json inválido (parse): {exc}",
            file=sys.stderr,
        )
        observed = None
    if observed is None:
        return _emit_observation_missing(workspace, mission)

    # 4. kanban-candidates.json (opcional, silencioso se ausente/inválido)
    candidates: dict[str, Any] | None = None
    try:
        candidates = _read_json(base / "kanban-candidates.json")
    except json.JSONDecodeError:
        candidates = None

    # 5. classificar (comparação; aqui a precedência é BLOCKED > DRIFT > ALIGNED
    #    mas o _classify já retorna apenas uma string única)
    classification, divs = _classify(mission, observed)

    # 6. emitir painel
    print(render_panel(mission, observed, candidates, classification, divs))

    return {
        CLS_ALIGNED: EXIT_ALIGNED,
        CLS_BLOCKED: EXIT_BLOCKED,
        CLS_DRIFT: EXIT_DRIFT,
    }[classification]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="kryonix-navigator",
        description="Localizador read-only do estado operacional Kryonix.",
    )
    p.add_argument(
        "--workspace",
        type=Path,
        default=Path.home() / "Proyectos" / "kryonix-dev",
        help="Raiz do workspace (default: ~/Proyectos/kryonix-dev)",
    )
    args = p.parse_args(argv)
    return run(args.workspace)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
